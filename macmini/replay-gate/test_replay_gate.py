#!/usr/bin/env python3
"""Subprocess tests for replay_gate.py using isolated temporary fixtures only."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "replay_gate.py"
SCHEMA = "jcv.podcast-replay/v1"
INPUTS_DIGEST = "a" * 64
DIFF_HASH_1 = "1" * 64
DIFF_HASH_2 = "2" * 64
DIFF_HASH_3 = "3" * 64
DIFF_HASH_4 = "4" * 64

CANARY_ENV = "CANARY_ENV_TOKEN_987654"
CANARY_WORKDIR = "CANARY_WORKDIR_TOKEN"
CANARY_PROGARG = "CANARY_PROGARG_TOKEN"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot_tree(root: Path):
    """Capture relative paths, entry types, and content hashes/link targets."""
    entries = {}
    root = Path(root)
    if root.is_symlink():
        return {".": ("symlink", os.readlink(root))}
    if root.is_file():
        return {".": ("file", sha256_bytes(root.read_bytes()))}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur = Path(dirpath)
        rel_dir = cur.relative_to(root).as_posix()
        entries[rel_dir] = ("dir", "")
        for name in list(dirnames):
            full = cur / name
            if full.is_symlink():
                entries[full.relative_to(root).as_posix()] = ("symlink", os.readlink(full))
                dirnames.remove(name)
        for name in filenames:
            full = cur / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                entries[rel] = ("symlink", os.readlink(full))
            else:
                mode = os.lstat(full).st_mode
                if stat.S_ISREG(mode):
                    entries[rel] = ("file", sha256_bytes(full.read_bytes()))
                else:
                    entries[rel] = ("other", str(stat.S_IFMT(mode)))
    return entries


def iso_now(offset_seconds: int = -60, tz_offset_hours: int = 8, z_suffix: bool = False) -> str:
    tz = timezone.utc if z_suffix else timezone(timedelta(hours=tz_offset_hours))
    dt = (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).astimezone(tz)
    text = dt.replace(microsecond=0).isoformat()
    if z_suffix and text.endswith("+00:00"):
        return text[:-6] + "Z"
    return text


class ReplayGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="jo66-replay-gate-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.formal_root = self.root / "formal-root"
        self.receipts = self.root / "receipts"
        self.feed_plist = self.root / "jcv-podcast-drive-feed.plist"
        self.git_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.root / "home"),
            "LANG": "C",
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        (self.root / "home").mkdir()
        self._init_repo()
        self._init_formal_root(self.baseline)
        self._write_plist(self.baseline)
        self.receipts.mkdir(parents=True)
        (self.receipts / "inputs.sha256").write_text(
            f"{INPUTS_DIGEST}  replay-inputs.tar\n",
            encoding="utf-8",
        )

    def _git(self, *args, cwd=None, check=True):
        cmd = [
            "git",
            "-C",
            str(cwd or self.repo),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ]
        proc = subprocess.run(cmd, env=self.git_env, capture_output=True, text=True)
        if check and proc.returncode != 0:
            raise AssertionError(f"git failed: {args}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.strip()

    def _commit(self, files, message="commit", allow_empty=False, cwd=None):
        repo = cwd or self.repo
        for rel, content in files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            data = content if isinstance(content, bytes) else content.encode("utf-8")
            path.write_bytes(data)
        self._git("add", "-A", cwd=repo)
        extra = ["--allow-empty"] if allow_empty else []
        self._git("commit", "-q", *extra, "-m", message, cwd=repo)
        return self._git("rev-parse", "HEAD", cwd=repo)

    def _init_repo(self):
        self.repo.mkdir()
        self._git("init", "-q", "-b", "main")
        self.manifest_v1 = json.dumps({"schema": "v1", "version": 1}, indent=2) + "\n"
        self.manifest_v2 = json.dumps({"schema": "v1", "version": 2}, indent=2) + "\n"
        self.baseline = self._commit(
            {
                "deploy/vm-runtime-manifest.json": self.manifest_v1,
                "podcast/app.py": "print('v1')\n",
                "docs/guide.md": "guide v1\n",
                "README.md": "readme v1\n",
                "AGENTS.md": "agents v1\n",
                "CLAUDE.md": "claude v1\n",
                "INDEX.md": "index v1\n",
                ".github/workflows/ci.yml": "name: ci\n",
            },
            message="baseline",
        )
        self.release = self._commit(
            {
                "deploy/vm-runtime-manifest.json": self.manifest_v2,
                "podcast/app.py": "print('v2')\n",
            },
            message="release",
        )

    def _init_formal_root(self, commit_sha: str, manifest_override=None):
        manifest_path = self.formal_root / "deploy" / "vm-runtime-manifest.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        if manifest_override is not None:
            data = manifest_override if isinstance(manifest_override, bytes) else manifest_override.encode("utf-8")
        else:
            data = subprocess.check_output(
                ["git", "-C", str(self.repo), "show", f"{commit_sha}:deploy/vm-runtime-manifest.json"],
                env=self.git_env,
            )
        manifest_path.write_bytes(data)

    def _write_plist(self, baseline_sha: str, prog_args=None, path=None):
        target_path = path or self.feed_plist
        if prog_args is None:
            prog_args = [
                "/bin/sh",
                "-c",
                f"echo {CANARY_PROGARG}",
                "--",
                f"/fake/releases/{baseline_sha}",
            ]
        doc = {
            "Label": "test.jcv.podcast-drive-feed",
            "ProgramArguments": prog_args,
            "WorkingDirectory": f"/fake/{CANARY_WORKDIR}",
            "EnvironmentVariables": {"SECRET_MARKER": CANARY_ENV},
        }
        with target_path.open("wb") as stream:
            plistlib.dump(doc, stream)

    def _make_receipt(self, target="formal-root", release=None, baseline=None, **overrides):
        data = {
            "schema": SCHEMA,
            "target": target,
            "release_sha": release or self.release,
            "baseline_sha": baseline or self.baseline,
            "inputs_sha256": INPUTS_DIGEST,
            "episodes": ["EP82", "EP83", "EP84"],
            "expected_outputs": {"EP82": 3, "EP83": 4, "EP84": 5},
            "compared": {"EP82": 3, "EP83": 4, "EP84": 5},
            "differences": [],
            "result": "pass",
            "finished_at": iso_now(),
        }
        data.update(overrides)
        if "expectations" not in overrides:
            data["expectations"] = [
                {"episode": ep, "name": f"{ep}-check", "ok": True}
                for ep in data["episodes"]
            ]
        return data

    def _write_receipt(self, data, target="formal-root", release=None, raw_bytes=None):
        path = self.receipts / target / f"{release or self.release}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw_bytes is None:
            raw_bytes = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        path.write_bytes(raw_bytes)
        return path, raw_bytes

    def _run_gate(self, *args, env=None, timeout=45):
        run_env = os.environ.copy()
        run_env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env is not None:
            run_env = env
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=run_env,
            timeout=timeout,
        )
        combined = proc.stdout + "\n" + proc.stderr
        self.assertNotIn("Traceback", combined, f"unexpected traceback:\n{combined}")
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        last_line = lines[-1] if lines else ""
        return proc.returncode, last_line, proc.stdout, proc.stderr

    def _run_target(self, target="formal-root", baseline=None, release=None, extra_args=(), env=None, timeout=45):
        args = [
            "--target",
            target,
            "--baseline",
            baseline or self.baseline,
            "--release",
            release or self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(self.repo),
        ]
        if target == "formal-root":
            args += ["--formal-root", str(self.formal_root)]
        else:
            args += ["--feed-plist", str(self.feed_plist)]
        args += list(extra_args)
        return self._run_gate(*args, env=env, timeout=timeout)

    def _assert_stop(self, result, expected_code=None):
        code, last_line, stdout, stderr = result
        self.assertEqual(code, 2, f"expected exit 2, got {code}\nstdout={stdout}\nstderr={stderr}")
        self.assertTrue(last_line.startswith("GATE_STOP "), f"bad stop line: {last_line!r}\nstderr={stderr}")
        if expected_code is not None:
            parts = last_line.split()
            self.assertGreaterEqual(len(parts), 3, f"stop line missing code/reason: {last_line!r}")
            self.assertEqual(parts[1], expected_code, f"expected {expected_code}, got {last_line!r}")

    def _assert_no_canaries(self, stdout, stderr):
        combined = stdout + "\n" + stderr
        for canary in (CANARY_ENV, CANARY_WORKDIR, CANARY_PROGARG):
            self.assertNotIn(canary, combined, f"plist canary leaked: {canary}\n{combined}")

    # --- Happy paths ---

    def test_formal_root_ok_and_read_only(self):
        _, raw = self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        expected_sha = sha256_bytes(raw)

        before_repo = snapshot_tree(self.repo)
        before_formal = snapshot_tree(self.formal_root)
        before_receipts = snapshot_tree(self.receipts)

        code, last_line, stdout, stderr = self._run_target("formal-root")
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        expected_prefix = (
            f"GATE_OK target=formal-root release={self.release[:12]} baseline={self.baseline[:12]} "
            f"episodes=3 compared=12 differences=0 expectations=3 receipt_sha256={expected_sha}"
        )
        self.assertTrue(last_line.startswith(expected_prefix), f"got: {last_line!r}")
        self.assertIn("overrides=", last_line)
        self.assertIn("--receipts", last_line)
        self.assertIn("--repo", last_line)
        self.assertIn("--formal-root", last_line)

        self.assertEqual(snapshot_tree(self.repo), before_repo)
        self.assertEqual(snapshot_tree(self.formal_root), before_formal)
        self.assertEqual(snapshot_tree(self.receipts), before_receipts)

    def test_formal_root_ok_with_valid_differences_and_extra_episode(self):
        diffs = [
            {
                "episode": "EP82",
                "file": "notify.txt",
                "old_sha256": DIFF_HASH_1,
                "new_sha256": DIFF_HASH_2,
                "reason": "更新通知文字格式",
            },
            {
                "episode": "EP83",
                "file": "added.txt",
                "old_sha256": None,
                "new_sha256": DIFF_HASH_3,
                "reason": "新增輸出檔",
            },
            {
                "episode": "EP84",
                "file": "removed.txt",
                "old_sha256": DIFF_HASH_4,
                "new_sha256": None,
                "reason": "移除舊暫存輸出",
            },
        ]
        receipt = self._make_receipt(
            target="formal-root",
            episodes=["EP82", "EP83", "EP84", "EP85"],
            expected_outputs={"EP82": 2, "EP83": 3, "EP84": 4, "EP85": 1},
            compared={"EP82": 3, "EP83": 3, "EP84": 5, "EP85": 1},
            differences=diffs,
            expectations=[
                {"episode": "EP82", "name": "notify-count", "ok": True},
                {"episode": "EP82", "name": "exit-code", "ok": True},
                {"episode": "EP83", "name": "notify-count", "ok": True},
                {"episode": "EP84", "name": "notify-count", "ok": True},
                {"episode": "EP85", "name": "notify-count", "ok": True},
            ],
            finished_at=iso_now(offset_seconds=300, z_suffix=True),
        )
        _, raw = self._write_receipt(receipt, target="formal-root")
        expected_sha = sha256_bytes(raw)

        code, last_line, stdout, stderr = self._run_target("formal-root")
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("episodes=4 compared=12 differences=3 expectations=5", last_line)
        self.assertIn(f"receipt_sha256={expected_sha}", last_line)

    def test_drive_feed_ok_with_trailing_slash_and_no_plist_leak(self):
        self._write_plist(
            self.baseline,
            prog_args=[
                "/bin/sh",
                "-c",
                f"echo {CANARY_PROGARG}",
                "--",
                f"/fake/releases/{self.baseline}/",
            ],
        )
        _, raw = self._write_receipt(self._make_receipt(target="drive-feed"), target="drive-feed")
        expected_sha = sha256_bytes(raw)
        before_plist = snapshot_tree(self.feed_plist)

        code, last_line, stdout, stderr = self._run_target("drive-feed")
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(
            last_line.startswith(
                f"GATE_OK target=drive-feed release={self.release[:12]} baseline={self.baseline[:12]} "
                f"episodes=3 compared=12 differences=0 expectations=3 receipt_sha256={expected_sha}"
            ),
            f"got: {last_line!r}",
        )
        self.assertIn("--feed-plist", last_line)
        self._assert_no_canaries(stdout, stderr)
        self.assertEqual(snapshot_tree(self.feed_plist), before_plist)

    # --- 10 spec failure modes ---

    def test_1_missing_receipt_stops(self):
        before_repo = snapshot_tree(self.repo)
        before_formal = snapshot_tree(self.formal_root)
        before_receipts = snapshot_tree(self.receipts)

        result = self._run_target("formal-root")
        self._assert_stop(result, "NO_RECEIPT")

        self.assertEqual(snapshot_tree(self.repo), before_repo)
        self.assertEqual(snapshot_tree(self.formal_root), before_formal)
        self.assertEqual(snapshot_tree(self.receipts), before_receipts)

    def test_2_corrupt_receipt_variants_stop(self):
        target_dir = self.receipts / "formal-root"
        target_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = target_dir / f"{self.release}.json"
        exps_json = json.dumps(
            [{"episode": ep, "name": f"{ep}-check", "ok": True} for ep in ("EP82", "EP83", "EP84")]
        )

        # Invalid JSON syntax
        self._write_receipt(None, raw_bytes=b"{not valid json")
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_CORRUPT")

        # Non-object JSON
        self._write_receipt(None, raw_bytes=b"[]")
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_CORRUPT")

        # Duplicate top-level key (single defect: valid expectations included)
        dup_top = (
            '{"schema":"jcv.podcast-replay/v1","target":"formal-root",'
            f'"release_sha":"{self.release}","baseline_sha":"{self.baseline}",'
            f'"inputs_sha256":"{INPUTS_DIGEST}","episodes":["EP82","EP83","EP84"],'
            '"expected_outputs":{"EP82":1,"EP83":1,"EP84":1},'
            '"compared":{"EP82":1,"EP83":1,"EP84":1},"differences":[],'
            f'"expectations":{exps_json},'
            f'"result":"fail","result":"pass","finished_at":"{iso_now()}"}}'
        ).encode("utf-8")
        self._write_receipt(None, raw_bytes=dup_top)
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_DUPLICATE_KEY")

        # Duplicate nested key (single defect: valid expectations included)
        dup_nested = (
            '{"schema":"jcv.podcast-replay/v1","target":"formal-root",'
            f'"release_sha":"{self.release}","baseline_sha":"{self.baseline}",'
            f'"inputs_sha256":"{INPUTS_DIGEST}","episodes":["EP82","EP83","EP84"],'
            '"expected_outputs":{"EP82":1,"EP82":2,"EP83":1,"EP84":1},'
            '"compared":{"EP82":2,"EP83":1,"EP84":1},"differences":[],'
            f'"expectations":{exps_json},'
            f'"result":"pass","finished_at":"{iso_now()}"}}'
        ).encode("utf-8")
        self._write_receipt(None, raw_bytes=dup_nested)
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_DUPLICATE_KEY")

        # Symlink receipt
        real_file = self.root / "real-receipt.json"
        real_file.write_text(json.dumps(self._make_receipt(target="formal-root")), encoding="utf-8")
        receipt_path.unlink()
        receipt_path.symlink_to(real_file)
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_IS_SYMLINK")
        receipt_path.unlink()

        # Directory at receipt path
        receipt_path.mkdir()
        self._assert_stop(self._run_target("formal-root"), "RECEIPT_NOT_FILE")

    def test_3_target_mismatch_stops(self):
        self._write_receipt(self._make_receipt(target="formal-root", schema="bad.schema/v0"), target="formal-root")
        self._assert_stop(self._run_target("formal-root"), "BAD_SCHEMA")

        self._write_receipt(self._make_receipt(target="drive-feed"), target="formal-root")
        self._assert_stop(self._run_target("formal-root"), "TARGET_MISMATCH")

    def test_4_release_sha_mismatch_stops(self):
        self._write_receipt(self._make_receipt(target="formal-root", release=self.baseline), target="formal-root")
        self._assert_stop(self._run_target("formal-root"), "RELEASE_MISMATCH")

    def test_5_baseline_sha_mismatch_stops(self):
        other = self._commit({"podcast/other.py": "x\n"}, message="other")
        self._write_receipt(self._make_receipt(target="formal-root", baseline=other), target="formal-root")
        self._assert_stop(self._run_target("formal-root"), "BASELINE_MISMATCH")

    def test_6_inputs_sha256_mismatch_and_missing_stop(self):
        self._write_receipt(
            self._make_receipt(target="formal-root", inputs_sha256="b" * 64),
            target="formal-root",
        )
        self._assert_stop(self._run_target("formal-root"), "INPUTS_MISMATCH")

        self._write_receipt(
            self._make_receipt(target="formal-root", inputs_sha256="not-a-sha"),
            target="formal-root",
        )
        self._assert_stop(self._run_target("formal-root"), "BAD_INPUTS_SHA")

        self._write_receipt(
            self._make_receipt(target="formal-root", inputs_sha256=INPUTS_DIGEST + "\n"),
            target="formal-root",
        )
        self._assert_stop(self._run_target("formal-root"), "BAD_INPUTS_SHA")

        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        (self.receipts / "inputs.sha256").unlink()
        self._assert_stop(self._run_target("formal-root"), "INPUTS_FILE_MISSING")

    def test_7_missing_or_mismatched_episodes_stop(self):
        # Missing EP84
        self._write_receipt(
            self._make_receipt(
                episodes=["EP82", "EP83"],
                expected_outputs={"EP82": 3, "EP83": 4},
                compared={"EP82": 3, "EP83": 4},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "MISSING_EPISODE")

        # Duplicate episode (single defect: explicit valid 3-episode expectations)
        self._write_receipt(
            self._make_receipt(
                episodes=["EP82", "EP83", "EP84", "EP84"],
                expected_outputs={"EP82": 3, "EP83": 4, "EP84": 5},
                compared={"EP82": 3, "EP83": 4, "EP84": 5},
                expectations=[
                    {"episode": "EP82", "name": "EP82-check", "ok": True},
                    {"episode": "EP83", "name": "EP83-check", "ok": True},
                    {"episode": "EP84", "name": "EP84-check", "ok": True},
                ],
            )
        )
        self._assert_stop(self._run_target("formal-root"), "DUPLICATE_EPISODE")

        # Key mismatch between episodes and compared (different key set)
        self._write_receipt(
            self._make_receipt(
                episodes=["EP82", "EP83", "EP84"],
                expected_outputs={"EP82": 3, "EP83": 4, "EP84": 5},
                compared={"EP82": 3, "EP83": 4, "EP85": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_KEYS_MISMATCH")

        # Key mismatch between episodes and compared (extra key)
        self._write_receipt(
            self._make_receipt(
                episodes=["EP82", "EP83", "EP84"],
                expected_outputs={"EP82": 3, "EP83": 4, "EP84": 5},
                compared={"EP82": 3, "EP83": 4, "EP84": 5, "EP85": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_KEYS_MISMATCH")

        # Key mismatch between episodes and compared (missing key)
        self._write_receipt(
            self._make_receipt(
                episodes=["EP82", "EP83", "EP84"],
                expected_outputs={"EP82": 3, "EP83": 4, "EP84": 5},
                compared={"EP82": 3, "EP83": 4},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_KEYS_MISMATCH")

    def test_8_compared_zero_insufficient_or_bool_stops(self):
        # compared is 0
        self._write_receipt(
            self._make_receipt(
                expected_outputs={"EP82": 1, "EP83": 1, "EP84": 1},
                compared={"EP82": 0, "EP83": 1, "EP84": 1},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_TOO_LOW")

        # compared less than expected_outputs
        self._write_receipt(
            self._make_receipt(
                expected_outputs={"EP82": 3, "EP83": 4, "EP84": 5},
                compared={"EP82": 3, "EP83": 3, "EP84": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_TOO_LOW")

        # expected_outputs is 0 (single defect: compared > 0)
        self._write_receipt(
            self._make_receipt(
                expected_outputs={"EP82": 0, "EP83": 4, "EP84": 5},
                compared={"EP82": 1, "EP83": 4, "EP84": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "BAD_EXPECTED_COUNT")

        # boolean True is not an integer count
        self._write_receipt(
            self._make_receipt(
                expected_outputs={"EP82": True, "EP83": 4, "EP84": 5},
                compared={"EP82": 1, "EP83": 4, "EP84": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "BAD_EXPECTED_COUNT")

        self._write_receipt(
            self._make_receipt(
                expected_outputs={"EP82": 1, "EP83": 4, "EP84": 5},
                compared={"EP82": True, "EP83": 4, "EP84": 5},
            )
        )
        self._assert_stop(self._run_target("formal-root"), "COMPARED_TOO_LOW")

    def test_9_differences_validation_and_pass_with_empty_reason_stops(self):
        invalid_diffs = [
            # Empty reason while result is "pass"
            ("MISSING_DIFF_REASON", [
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_2,
                    "reason": "",
                }
            ]),
            # Whitespace-only reason while result is "pass"
            ("MISSING_DIFF_REASON", [
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_2,
                    "reason": "   \t\n  ",
                }
            ]),
            # Both hashes null
            ("BAD_DIFFERENCE_HASH", [
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": None,
                    "new_sha256": None,
                    "reason": "有理由",
                }
            ]),
            # Identical hashes
            ("BAD_DIFFERENCE_HASH", [
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_1,
                    "reason": "相同檢查碼不可算不同",
                }
            ]),
            # Duplicate (episode, file)
            ("DUPLICATE_DIFFERENCE", [
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_2,
                    "reason": "第一筆",
                },
                {
                    "episode": "EP82",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_2,
                    "new_sha256": DIFF_HASH_3,
                    "reason": "重複同集同檔",
                },
            ]),
            # Unknown episode
            ("BAD_DIFFERENCE_EPISODE", [
                {
                    "episode": "EP99",
                    "file": "a.txt",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_2,
                    "reason": "不存在的集數",
                }
            ]),
            # Empty file name
            ("BAD_DIFFERENCE_FILE", [
                {
                    "episode": "EP82",
                    "file": "  ",
                    "old_sha256": DIFF_HASH_1,
                    "new_sha256": DIFF_HASH_2,
                    "reason": "空白檔名",
                }
            ]),
            # Trailing newline in sha256 must be rejected by fullmatch
            ("BAD_DIFFERENCE_HASH", [
                {
                    "episode": "EP82",
                    "file": "newline.txt",
                    "old_sha256": DIFF_HASH_1 + "\n",
                    "new_sha256": DIFF_HASH_2,
                    "reason": "檢查碼尾巴多換行",
                }
            ]),
        ]
        for idx, (expected_code, diffs) in enumerate(invalid_diffs):
            with self.subTest(case=idx):
                self._write_receipt(self._make_receipt(differences=diffs, result="pass"))
                self._assert_stop(self._run_target("formal-root"), expected_code)

    def test_11_expectations_validation_stops(self):
        base_ok = [
            {"episode": "EP82", "name": "check-a", "ok": True},
            {"episode": "EP83", "name": "check-a", "ok": True},
            {"episode": "EP84", "name": "check-a", "ok": True},
        ]
        invalid_cases = [
            # ok is false while result is pass
            ("ok_false", "EXPECTATION_NOT_TRUE", [
                {"episode": "EP82", "name": "check-a", "ok": False},
                {"episode": "EP83", "name": "check-a", "ok": True},
                {"episode": "EP84", "name": "check-a", "ok": True},
            ]),
            # ok is integer 1 (not JSON true)
            ("ok_int_1", "EXPECTATION_NOT_TRUE", [
                {"episode": "EP82", "name": "check-a", "ok": 1},
                {"episode": "EP83", "name": "check-a", "ok": True},
                {"episode": "EP84", "name": "check-a", "ok": True},
            ]),
            # ok is string "true" (not JSON true)
            ("ok_str_true", "EXPECTATION_NOT_TRUE", [
                {"episode": "EP82", "name": "check-a", "ok": "true"},
                {"episode": "EP83", "name": "check-a", "ok": True},
                {"episode": "EP84", "name": "check-a", "ok": True},
            ]),
            # missing EP84
            ("missing_episode", "EXPECTATIONS_MISSING_EPISODE", [
                {"episode": "EP82", "name": "check-a", "ok": True},
                {"episode": "EP83", "name": "check-a", "ok": True},
            ]),
            # duplicate (episode, name)
            ("duplicate_name", "DUPLICATE_EXPECTATION", base_ok + [
                {"episode": "EP82", "name": " check-a ", "ok": True},
            ]),
            # whitespace-only name
            ("empty_name", "BAD_EXPECTATION_NAME", [
                {"episode": "EP82", "name": "   ", "ok": True},
                {"episode": "EP83", "name": "check-a", "ok": True},
                {"episode": "EP84", "name": "check-a", "ok": True},
            ]),
            # unknown episode
            ("unknown_episode", "BAD_EXPECTATION_EPISODE", base_ok + [
                {"episode": "EP99", "name": "check-x", "ok": True},
            ]),
            # non-list expectations
            ("not_a_list", "BAD_EXPECTATIONS", {"EP82": True}),
        ]
        for label, expected_code, exps in invalid_cases:
            with self.subTest(case=label):
                self._write_receipt(self._make_receipt(expectations=exps, result="pass"))
                self._assert_stop(self._run_target("formal-root"), expected_code)

        # Entire expectations field missing
        with self.subTest(case="field_missing"):
            receipt = self._make_receipt(result="pass")
            del receipt["expectations"]
            self._write_receipt(receipt)
            self._assert_stop(self._run_target("formal-root"), "BAD_EXPECTATIONS")

    def test_10_result_fail_and_finished_at_checks_stop(self):
        self._write_receipt(self._make_receipt(result="fail"))
        self._assert_stop(self._run_target("formal-root"), "RESULT_NOT_PASS")

        # Naive timestamp (no timezone)
        self._write_receipt(self._make_receipt(finished_at="2026-12-26T10:00:00"))
        self._assert_stop(self._run_target("formal-root"), "BAD_FINISHED_AT")

        # Invalid timestamp string
        self._write_receipt(self._make_receipt(finished_at="not-a-timestamp"))
        self._assert_stop(self._run_target("formal-root"), "BAD_FINISHED_AT")

        # Invalid timezone offsets
        for bad_ts in (
            "2020-01-01T00:00:00+08:99",
            "2020-01-01T00:00:00+00:60",
            "2020-01-01T00:00:00+15:00",
            "2020-01-01T00:00:00-15:00",
            "2020-01-01T00:00:00+14:30",
        ):
            with self.subTest(bad_ts=bad_ts):
                self._write_receipt(self._make_receipt(finished_at=bad_ts))
                self._assert_stop(self._run_target("formal-root"), "BAD_FINISHED_AT")

        # Trailing newline in timestamp must be rejected by fullmatch
        self._write_receipt(self._make_receipt(finished_at=iso_now() + "\n"))
        self._assert_stop(self._run_target("formal-root"), "BAD_FINISHED_AT")

        # Future beyond 10 minutes
        self._write_receipt(self._make_receipt(finished_at=iso_now(offset_seconds=900)))
        self._assert_stop(self._run_target("formal-root"), "FINISHED_AT_FUTURE")

        # Valid +14:00 past offset passes
        self._write_receipt(self._make_receipt(finished_at="2026-01-01T00:00:00+14:00"))
        code, last_line, stdout, stderr = self._run_target("formal-root")
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(last_line.startswith("GATE_OK "))

    # --- Live baseline checks ---

    def test_live_formal_root_manifest_mismatch_stops(self):
        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        self._init_formal_root(self.release, manifest_override=self.manifest_v2)
        self._assert_stop(self._run_target("formal-root"), "BASELINE_MISMATCH")

    def test_live_formal_root_git_head_matches_but_manifest_differs_stops(self):
        # Create a real git repo in formal_root whose HEAD == self.baseline,
        # but overwrite deploy/vm-runtime-manifest.json with v2 bytes.
        formal_git = self.root / "formal-git-root"
        self._git("clone", "-q", str(self.repo), str(formal_git), cwd=self.root)
        self._git("checkout", "-q", self.baseline, cwd=formal_git)
        self.assertEqual(self._git("rev-parse", "HEAD", cwd=formal_git), self.baseline)
        (formal_git / "deploy" / "vm-runtime-manifest.json").write_text(self.manifest_v2, encoding="utf-8")

        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        result = self._run_gate(
            "--target",
            "formal-root",
            "--baseline",
            self.baseline,
            "--release",
            self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(self.repo),
            "--formal-root",
            str(formal_git),
        )
        self._assert_stop(result, "BASELINE_MISMATCH")

    def test_live_drive_feed_baseline_mismatch_and_bad_plist_no_leak(self):
        self._write_receipt(self._make_receipt(target="drive-feed"), target="drive-feed")

        # Wrong baseline dir name
        self._write_plist(self.release)
        res = self._run_target("drive-feed")
        self._assert_stop(res, "BASELINE_MISMATCH")
        self._assert_no_canaries(res[2], res[3])

        # Too few ProgramArguments
        self._write_plist(self.baseline, prog_args=["/bin/sh", "-c", CANARY_PROGARG])
        res = self._run_target("drive-feed")
        self._assert_stop(res, "FEED_PLIST_INVALID")
        self._assert_no_canaries(res[2], res[3])

        # Corrupt plist containing canary
        self.feed_plist.write_text(f"<plist>{CANARY_ENV}</plist>", encoding="utf-8")
        res = self._run_target("drive-feed")
        self._assert_stop(res, "FEED_PLIST_CORRUPT")
        self._assert_no_canaries(res[2], res[3])

    # --- Doc / GitHub-only diff checks ---

    def test_docs_and_github_only_diff_skips_receipt(self):
        self._git("checkout", "-q", "-b", "docs-only", self.baseline)
        docs_release = self._commit(
            {
                "docs/guide.md": "guide v2\n",
                ".github/workflows/ci.yml": "name: ci-v2\n",
                "README.md": "readme v2\n",
                "AGENTS.md": "agents v2\n",
                "CLAUDE.md": "claude v2\n",
                "INDEX.md": "index v2\n",
            },
            message="docs only",
        )
        code, last_line, stdout, stderr = self._run_target("formal-root", release=docs_release)
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(
            last_line.startswith("GATE_NOT_NEEDED target=formal-root 只改文件或 GitHub 設定，6 檔"),
            f"got: {last_line!r}",
        )

    def test_docs_plus_podcast_method_md_requires_receipt(self):
        self._git("checkout", "-q", "-b", "method-change", self.baseline)
        rel = self._commit(
            {
                "docs/a.md": "doc\n",
                "podcast/method/x.md": "writer rule\n",
            },
            message="doc plus method",
        )
        # No receipt -> must stop
        self._assert_stop(self._run_target("formal-root", release=rel), "NO_RECEIPT")
        # Valid receipt -> must pass
        self._write_receipt(self._make_receipt(target="formal-root", release=rel), target="formal-root", release=rel)
        code, last_line, stdout, stderr = self._run_target("formal-root", release=rel)
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(last_line.startswith("GATE_OK "))

    def test_rename_code_into_docs_requires_receipt(self):
        self._git("checkout", "-q", "-b", "rename-into-docs", self.baseline)
        self._git("mv", "podcast/app.py", "docs/app.py")
        self._git("commit", "-q", "-m", "move code into docs")
        rel = self._git("rev-parse", "HEAD")
        self._assert_stop(self._run_target("formal-root", release=rel), "NO_RECEIPT")

    def test_empty_diff_stops(self):
        self._git("checkout", "-q", "-b", "empty-diff", self.baseline)
        rel = self._commit({}, message="empty", allow_empty=True)
        self._write_receipt(self._make_receipt(target="formal-root", release=rel), target="formal-root", release=rel)
        self._assert_stop(self._run_target("formal-root", release=rel), "EMPTY_DIFF")

    # --- Robustness ---

    def test_invalid_cli_args_and_shas_stop(self):
        fake_paths = (
            "--receipts",
            str(self.receipts),
            "--repo",
            str(self.repo),
            "--formal-root",
            str(self.formal_root),
        )
        self._assert_stop(self._run_gate(), "INVALID_ARGS")
        self._assert_stop(self._run_gate("--help"), "HELP")
        self._assert_stop(self._run_gate("-h"), "HELP")
        self._assert_stop(
            self._run_gate(
                "--targ", "formal-root", "--base", self.baseline, "--rel", self.release, *fake_paths
            ),
            "INVALID_ARGS",
        )
        self._assert_stop(
            self._run_gate(
                "--target", "unknown", "--baseline", self.baseline, "--release", self.release, *fake_paths
            ),
            "INVALID_ARGS",
        )
        self._assert_stop(
            self._run_gate(
                "--target", "formal-root", "--baseline", self.baseline, "--release", self.release, "--bogus", *fake_paths
            ),
            "INVALID_ARGS",
        )
        self._assert_stop(self._run_target("formal-root", baseline=self.baseline.upper()), "INVALID_SHA")
        self._assert_stop(self._run_target("formal-root", baseline=self.baseline + "\n"), "INVALID_SHA")
        self._assert_stop(self._run_target("formal-root", release=self.release + "\n"), "INVALID_SHA")
        self._assert_stop(self._run_target("formal-root", release="abc123"), "INVALID_SHA")
        self._assert_stop(self._run_target("formal-root", baseline=self.baseline, release=self.baseline), "SAME_SHA")
        self._assert_stop(self._run_target("formal-root", release="f" * 40), "COMMIT_NOT_FOUND")

    def test_git_env_vars_in_caller_ignored(self):
        other_repo = self.root / "other-repo"
        other_repo.mkdir()
        self._git("init", "-q", "-b", "main", cwd=other_repo)
        self._commit({"unrelated.txt": "other\n"}, message="other", cwd=other_repo)
        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")

        # Subtest A: caller GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE point to another repo;
        # gate must still inspect --repo and pass.
        env_other = os.environ.copy()
        env_other["PYTHONDONTWRITEBYTECODE"] = "1"
        env_other["GIT_DIR"] = str(other_repo / ".git")
        env_other["GIT_WORK_TREE"] = str(other_repo)
        env_other["GIT_INDEX_FILE"] = str(other_repo / ".git" / "index")
        code, last_line, stdout, stderr = self._run_target("formal-root", env=env_other)
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(last_line.startswith("GATE_OK "))

        # Subtest B: caller GIT_DIR/GIT_WORK_TREE point to a valid repo while --repo is not a repo;
        # gate must still stop.
        not_repo = self.root / "not-repo-with-env"
        not_repo.mkdir()
        env_self = os.environ.copy()
        env_self["PYTHONDONTWRITEBYTECODE"] = "1"
        env_self["GIT_DIR"] = str(self.repo / ".git")
        env_self["GIT_WORK_TREE"] = str(self.repo)
        res = self._run_gate(
            "--target",
            "formal-root",
            "--baseline",
            self.baseline,
            "--release",
            self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(not_repo),
            "--formal-root",
            str(self.formal_root),
            env=env_self,
        )
        self._assert_stop(res, "NOT_A_GIT_REPO")

    def test_git_env_hardening_passed_to_git(self):
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git)
        dump_file = self.root / "git-env.txt"
        fake_bin = self.root / "wrap-bin"
        fake_bin.mkdir()
        wrap_git = fake_bin / "git"
        wrap_git.write_text(
            f"#!/bin/sh\nenv | grep '^GIT_' | sort > '{dump_file}'\nexec '{real_git}' \"$@\"\n",
            encoding="utf-8",
        )
        wrap_git.chmod(0o755)
        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["GIT_DIR"] = str(self.root / "wrong.git")
        env["GIT_WORK_TREE"] = str(self.root / "wrong-tree")
        env["GIT_INDEX_FILE"] = str(self.root / "wrong-index")
        env["GIT_NO_LAZY_FETCH"] = "0"
        env["GIT_OPTIONAL_LOCKS"] = "1"

        code, last_line, stdout, stderr = self._run_target("formal-root", env=env)
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        self.assertTrue(last_line.startswith("GATE_OK "))
        lines = dump_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            lines,
            sorted([
                f"GIT_CEILING_DIRECTORIES={self.repo.resolve().parent}",
                "GIT_NO_LAZY_FETCH=1",
                "GIT_OPTIONAL_LOCKS=0",
            ]),
        )

    def test_stdout_failure_returns_2_without_traceback(self):
        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        base_args = [
            str(SCRIPT),
            "--target",
            "formal-root",
            "--baseline",
            self.baseline,
            "--release",
            self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(self.repo),
            "--formal-root",
            str(self.formal_root),
        ]
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        # 1. Broken pipe (read end closed before child writes)
        r_fd, w_fd = os.pipe()
        os.close(r_fd)
        try:
            proc = subprocess.run(
                [sys.executable, "-B", *base_args],
                stdout=w_fd,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
            )
        finally:
            os.close(w_fd)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")

        # 2. stdout fd 1 closed before Python starts
        proc = subprocess.run(
            [sys.executable, "-B", *base_args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            preexec_fn=lambda: os.close(1),
            env=env,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")

        # 3. Non-blocking full pipe with -u
        r_fd, w_fd = os.pipe()
        try:
            os.set_blocking(w_fd, False)
            chunk = b"x" * 4096
            while True:
                try:
                    os.write(w_fd, chunk)
                except BlockingIOError:
                    break
            proc = subprocess.run(
                [sys.executable, "-u", "-B", *base_args],
                stdout=w_fd,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
            )
        finally:
            os.close(r_fd)
            os.close(w_fd)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, b"")

    def test_fifo_paths_do_not_hang_and_stop(self):
        # 1. manifest is a FIFO
        manifest_fifo_root = self.root / "fifo-formal"
        (manifest_fifo_root / "deploy").mkdir(parents=True)
        os.mkfifo(manifest_fifo_root / "deploy" / "vm-runtime-manifest.json")
        self._write_receipt(self._make_receipt(target="formal-root"), target="formal-root")
        res = self._run_gate(
            "--target", "formal-root",
            "--baseline", self.baseline,
            "--release", self.release,
            "--receipts", str(self.receipts),
            "--repo", str(self.repo),
            "--formal-root", str(manifest_fifo_root),
            timeout=5,
        )
        self._assert_stop(res, "LIVE_MANIFEST_INVALID")

        # 2. plist is a FIFO
        fifo_plist = self.root / "fifo.plist"
        os.mkfifo(fifo_plist)
        self._write_receipt(self._make_receipt(target="drive-feed"), target="drive-feed")
        res = self._run_gate(
            "--target", "drive-feed",
            "--baseline", self.baseline,
            "--release", self.release,
            "--receipts", str(self.receipts),
            "--repo", str(self.repo),
            "--feed-plist", str(fifo_plist),
            timeout=5,
        )
        self._assert_stop(res, "FEED_PLIST_INVALID")

        # 3. inputs.sha256 is a FIFO
        fifo_receipts = self.root / "fifo-receipts"
        (fifo_receipts / "formal-root").mkdir(parents=True)
        os.mkfifo(fifo_receipts / "inputs.sha256")
        (fifo_receipts / "formal-root" / f"{self.release}.json").write_text(
            json.dumps(self._make_receipt(target="formal-root")),
            encoding="utf-8",
        )
        res = self._run_gate(
            "--target", "formal-root",
            "--baseline", self.baseline,
            "--release", self.release,
            "--receipts", str(fifo_receipts),
            "--repo", str(self.repo),
            "--formal-root", str(self.formal_root),
            timeout=5,
        )
        self._assert_stop(res, "INPUTS_FILE_INVALID")

        # 4. receipt itself is a FIFO
        fifo_receipt_dir = self.root / "fifo-receipt-file"
        (fifo_receipt_dir / "formal-root").mkdir(parents=True)
        os.mkfifo(fifo_receipt_dir / "formal-root" / f"{self.release}.json")
        res = self._run_gate(
            "--target", "formal-root",
            "--baseline", self.baseline,
            "--release", self.release,
            "--receipts", str(fifo_receipt_dir),
            "--repo", str(self.repo),
            "--formal-root", str(self.formal_root),
            timeout=5,
        )
        self._assert_stop(res, "RECEIPT_NOT_FILE")

    def test_non_git_repo_and_subdir_inside_repo_stop(self):
        not_repo = self.root / "not-a-repo"
        not_repo.mkdir()
        res = self._run_gate(
            "--target",
            "formal-root",
            "--baseline",
            self.baseline,
            "--release",
            self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(not_repo),
            "--formal-root",
            str(self.formal_root),
        )
        self._assert_stop(res, "NOT_A_GIT_REPO")

        # Subdirectory inside a real git repo should not silently pass as a repo root
        subdir = self.repo / "docs"
        res2 = self._run_gate(
            "--target",
            "formal-root",
            "--baseline",
            self.baseline,
            "--release",
            self.release,
            "--receipts",
            str(self.receipts),
            "--repo",
            str(subdir),
            "--formal-root",
            str(self.formal_root),
        )
        self._assert_stop(res2, "NOT_A_GIT_REPO")

    def test_hanging_git_times_out_and_stops(self):
        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
        fake_git.chmod(0o755)
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"

        res = self._run_target("formal-root", env=env, timeout=45)
        self._assert_stop(res, "GIT_TIMEOUT")


if __name__ == "__main__":
    unittest.main(verbosity=2)
