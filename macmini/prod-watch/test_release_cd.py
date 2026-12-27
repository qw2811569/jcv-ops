#!/usr/bin/env python3
"""Isolated unit and contract tests for jcv-ops CD-1 (deploy/cd.json + prod-watch release.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
PINNED_PYTHON = "/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14"
CD_PULLER_DIR = REPO_ROOT / "macmini" / "cd-puller"
for p in (str(HERE), str(CD_PULLER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import demo_cd_e2e  # noqa: E402
import release  # noqa: E402
import validate_contract as vc  # noqa: E402


class ContractTests(unittest.TestCase):
    def test_repo_cd_contract_is_valid_and_scoped_to_prod_watch(self):
        contract_path = REPO_ROOT / "deploy" / "cd.json"
        registry_path = CD_PULLER_DIR / "registry.example.json"
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        registry = json.loads(registry_path.read_text(encoding="utf-8"))

        errors = vc.validate_contract(
            contract,
            registry=registry,
            expected_repo="qw2811569/jcv-ops",
            expected_branch="main",
        )
        self.assertEqual(errors, [])
        self.assertEqual(contract["required_checks"], ["check", "check-3.9"])
        self.assertEqual(contract.get("blackout_windows"), [])

        for required_gate in (
            "deploy/cd.json",
            "macmini/cd-puller/**",
            "macmini/mount/**",
            "imap-backup/**",
            "macmini/toolchains/**",
        ):
            self.assertIn(required_gate, contract.get("manual_gate_paths", []))

        by_id = {c["id"]: c for c in contract["components"]}
        self.assertEqual(set(by_id.keys()), {"prod-watch", "ha-pending", "podcast-login"})
        for component in by_id.values():
            for phase in ("preflight", "prepare_release", "activate", "healthcheck", "rollback"):
                for command in component[phase]:
                    self.assertEqual(command[:3], [PINNED_PYTHON, "-I", "-B"], (component["id"], phase))
        comp = by_id["prod-watch"]
        self.assertEqual(comp["runtime_root"], "/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch")
        self.assertEqual(comp["path_filters"], ["macmini/prod-watch/**"])
        hp = by_id["ha-pending"]
        self.assertEqual(hp["runtime_root"], "/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending")
        self.assertEqual(hp["path_filters"], ["macmini/ha-pending/**"])
        pl = by_id["podcast-login"]
        self.assertEqual(pl["runtime_root"], "/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login")
        self.assertEqual(pl["path_filters"], ["macmini/podcast-login/**"])

    def test_podcast_login_switches_releases_with_the_exported_source_tool(self):
        contract = json.loads((REPO_ROOT / "deploy" / "cd.json").read_text(encoding="utf-8"))
        podcast = next(c for c in contract["components"] if c["id"] == "podcast-login")
        for phase, target in (("activate", "{release_dir}"), ("rollback", "{prev_release_dir}")):
            self.assertEqual(podcast[phase], [[
                PINNED_PYTHON, "-I", "-B", "{source_dir}/macmini/podcast-login/release.py",
                "activate", "--target", target, "--link", "{current_link}",
            ]])
        for phase in ("preflight", "prepare_release", "activate", "healthcheck", "rollback"):
            for command in podcast[phase]:
                for arg in command:
                    self.assertFalse(arg.startswith(("{release_dir}/", "{prev_release_dir}/"))
                                     and arg.endswith(".py"), (phase, command))


class ReleaseToolTests(unittest.TestCase):
    def _make_fake_source(self, src_dir: Path) -> None:
        pw_dir = src_dir / "macmini" / "prod-watch"
        pw_dir.mkdir(parents=True, exist_ok=True)
        for name in ("prod_watch.py", "produce_check.py", "band_check.py", "feed_offload.py", "release.py", "config.json"):
            shutil.copy2(HERE / name, pw_dir / name)

    def test_preflight_prepare_verify_and_activate_flow(self):
        with tempfile.TemporaryDirectory(prefix="pw-rel-test-") as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            self._make_fake_source(src)

            # Missing external config.json must fail preflight
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(src, runtime_root)

            ext_cfg = runtime_root / "config.json"
            ext_cfg.write_text('{"schema": "jcv.prod-watch-config/v1", "host_label": "local"}\n', encoding="utf-8")
            pre_res = release.cmd_preflight(src, runtime_root)
            self.assertTrue(pre_res["ok"])

            # Bad syntax in source prod_watch.py must fail preflight
            bad_src = root / "bad-src"
            self._make_fake_source(bad_src)
            (bad_src / "macmini" / "prod-watch" / "prod_watch.py").write_text("def broken(:\n", encoding="utf-8")
            with self.assertRaises(release.ReleaseError):
                release.cmd_preflight(bad_src, runtime_root)

            # Prepare release v1
            sha1 = "a" * 40
            rel1 = runtime_root / "releases" / sha1
            prep_res = release.cmd_prepare(src, rel1, sha1)
            self.assertTrue(prep_res["ok"])
            self.assertEqual(sorted(prep_res["files"]), ["band_check.py", "config.default.json", "feed_offload.py", "prod_watch.py", "produce_check.py", "release.py"])
            self.assertFalse((rel1 / "config.json").exists())

            # Immutability: re-preparing same release dir must fail
            with self.assertRaises(release.ReleaseError):
                release.cmd_prepare(src, rel1, sha1)

            # Activate current symlink
            cur_link = runtime_root / "current"
            act_res = release.cmd_activate(rel1, cur_link)
            self.assertTrue(act_res["ok"])
            self.assertTrue(cur_link.is_symlink())
            self.assertEqual(cur_link.resolve(), rel1.resolve())
            self.assertEqual(ext_cfg.read_text(encoding="utf-8"), '{"schema": "jcv.prod-watch-config/v1", "host_label": "local"}\n')

            # Tampering a release file fails verify and blocks activate
            sha2 = "b" * 40
            rel2 = runtime_root / "releases" / sha2
            release.cmd_prepare(src, rel2, sha2)
            (rel2 / "prod_watch.py").write_text("# tampered\n", encoding="utf-8")
            ok, err, _ = release.verify_release_dir(rel2)
            self.assertFalse(ok)
            self.assertIn("checksum mismatch", err)
            with self.assertRaises(release.ReleaseError):
                release.cmd_activate(rel2, cur_link)

            # Unexpected untracked file in release dir fails verify
            sha3 = "c" * 40
            rel3 = runtime_root / "releases" / sha3
            release.cmd_prepare(src, rel3, sha3)
            (rel3 / "extra.txt").write_text("oops\n", encoding="utf-8")
            ok3, err3, _ = release.verify_release_dir(rel3)
            self.assertFalse(ok3)
            self.assertIn("unexpected release file", err3)

            # Refuse to overwrite a non-symlink directory at current_link
            non_link = runtime_root / "not-a-link"
            non_link.mkdir()
            with self.assertRaises(release.ReleaseError):
                release.cmd_activate(rel1, non_link)

    def test_release_cli_runs_under_python_isolated_mode(self):
        with tempfile.TemporaryDirectory(prefix="pw-rel-cli-") as tmp:
            root = Path(tmp)
            src = root / "src"
            runtime_root = root / "runtime" / "prod-watch"
            runtime_root.mkdir(parents=True)
            self._make_fake_source(src)
            (runtime_root / "config.json").write_text(
                '{"schema": "jcv.prod-watch-config/v1"}\n',
                encoding="utf-8",
            )
            sha = "d" * 40
            rel = runtime_root / "releases" / sha
            cur = runtime_root / "current"

            for cmd in (
                [sys.executable, "-I", "-B", str(HERE / "release.py"), "preflight", "--source-dir", str(src), "--runtime-root", str(runtime_root)],
                [sys.executable, "-I", "-B", str(HERE / "release.py"), "prepare", "--source-dir", str(src), "--release-dir", str(rel), "--sha", sha],
                [sys.executable, "-I", "-B", str(HERE / "release.py"), "verify", "--release-dir", str(rel)],
                [sys.executable, "-I", "-B", str(HERE / "release.py"), "activate", "--target", str(rel), "--link", str(cur)],
            ):
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertTrue(payload["ok"])


class PilotWrapperAndE2ETests(unittest.TestCase):
    def test_pilot_wrapper_respects_env_and_has_current_fallback(self):
        wrapper_path = CD_PULLER_DIR / "pilot-wrapper.sh"
        content = wrapper_path.read_text(encoding="utf-8")
        self.assertIn('PYTHON_BIN="${PYTHON_BIN:-' + PINNED_PYTHON + '}"', content)
        self.assertIn("/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/current/prod_watch.py", content)
        self.assertIn("/Volumes/JCV-Projects/runtime/jcv-ops/prod-watch/prod_watch.py", content)

        with tempfile.TemporaryDirectory(prefix="pw-wrapper-test-") as tmp:
            root = Path(tmp)
            pw_ok = root / "pw_ok.py"
            pw_ok.write_text("import sys; print('OVERRIDE_PW_OK'); sys.exit(0)\n", encoding="utf-8")
            cfg = root / "cfg.json"
            cfg.write_text("{}\n", encoding="utf-8")
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "PYTHON_BIN": sys.executable,
                "PROD_WATCH_SCRIPT": str(pw_ok),
                "PROD_WATCH_CONFIG": str(cfg),
                "CD_PULLER_SCRIPT": str(root / "missing_cd.py"),
                "CD_REGISTRY": str(root / "missing_reg.json"),
            }
            proc = subprocess.run(["/bin/bash", str(wrapper_path)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("OVERRIDE_PW_OK", proc.stdout)

    def test_demo_cd_e2e_passes(self):
        result = demo_cd_e2e.run_demo()
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["external_config_preserved"])
        statuses = [item["status"] for item in result["timeline"]]
        self.assertEqual(
            statuses,
            ["DEPLOYED", "NO_CHANGE", "DEPLOYED", "ROLLED_BACK", "NO_MATCHING_COMPONENTS", "MANUAL_GATE"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
