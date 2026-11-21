import contextlib
import errno
from io import StringIO
import json
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import probe
import receipt
import control

SHA = "a" * 40
TREE = "b" * 40
TAG = f"ops39-pilot-{SHA[:12]}"
NAME = "ops39-01234567-89ab-4def-8123-456789abcdef"
LABEL = receipt.runner_label(NAME)
REQUEST_ID = "3" * 32


class WorkflowReceipt(unittest.TestCase):
    def setUp(self):
        self.responses = {}
        for run_id, lane, label, machine, name, runner_id in (
            (1, "hosted", receipt.HOSTED_LABEL, "x86_64", "GitHub Actions 1", 0),
            (2, "mac", LABEL, "aarch64", NAME, 45),
        ):
            # Keep the fixture independent of the real GitHub API and never use its credentials.
            self.responses[f"actions/runs/{run_id}"] = {
                "id": run_id, "head_sha": SHA, "head_branch": TAG,
                "path": f"{receipt.WORKFLOW}@refs/tags/{TAG}",
                "event": "workflow_dispatch", "run_attempt": 1, "status": "completed",
                "conclusion": "success", "created_at": "2026-11-22T03:00:00Z",
                "display_title": f"OPS-39 {lane} {REQUEST_ID}",
            }
            self.responses[f"actions/runs/{run_id}/attempts/1/jobs?per_page=100"] = [
                {"jobs": [{
                    "run_id": run_id, "head_sha": SHA, "name": f"OPS check ({lane})",
                    "status": "completed", "labels": [label], "runner_id": runner_id,
                    "runner_name": name, "id": 100 + run_id, "conclusion": "success",
                    "started_at": "2026-11-22T03:00:04Z",
                    "completed_at": "2026-11-22T03:01:04Z",
                    "steps": [{"name": "執行 OPS check", "conclusion": "success"}],
                }]},
            ]
            self.responses[f"actions/jobs/{100 + run_id}/logs"] = "\n".join(
                f"2026-11-22T03:00:30.1234567Z {line}" for line in (
                    "printf 'OPS39_IDENTITY %s %s %s %s\\n'",
                    f"OPS39_IDENTITY {SHA} {SHA} {TREE} {machine}",
                    "Syntax PASS: .py=9, .sh=2, .mjs=1",
                    "Ran 2 tests in 0.001s", "Ran 3 tests in 0.002s",
                    "# tests 7", "jcv-ops checks PASS", "OPS39_MAX_RSS_KIB 12500",
                )
            )

    def get(self, endpoint, **kwargs):
        return self.responses[endpoint]

    def result(self):
        return receipt.compare(self.get, SHA, TREE, TAG, 1, 2, NAME, 45)

    def mac_job(self):
        return self.responses["actions/runs/2/attempts/1/jobs?per_page=100"][0]["jobs"][0]

    def test_two_exact_runs(self):
        result = self.result()
        self.assertTrue(result["verified"])
        self.assertEqual(result["mac"]["machine"], "aarch64")
        self.assertEqual(result["hosted"]["jobSeconds"], 60)
        self.assertEqual(result["hosted"]["queueSeconds"], 4)
        self.assertEqual(result["mac"]["jobId"], 102)
        self.assertEqual(result["mac"]["pythonTests"], 5)
        self.assertEqual(result["mac"]["nodeTests"], 7)
        self.assertEqual(result["mac"]["checkMaxRssKiB"], 12500)

    def test_wrong_architecture_tree_counts_or_skips_is_not_verified(self):
        path = "actions/jobs/102/logs"
        original = self.responses[path]
        for source, target in (("aarch64", "x86_64"), (TREE, "c" * 40), ("# tests 7", "# tests 6"),
                               ("# tests 7", "# tests 7\nOK (skipped=1)"),
                               ("# tests 7", "ℹ tests 7\nℹ skipped 1")):
            with self.subTest(source=source):
                self.responses[path] = original.replace(source, target)
                self.assertFalse(self.result()["verified"])

    def test_wrong_runner_or_routing_is_rejected(self):
        for field, value in (("runner_id", 50), ("labels", ["self-hosted", LABEL]),
                             ("labels", [receipt.LABEL_PREFIX.rstrip("-")])):
            with self.subTest(field=field):
                job = self.mac_job()
                original = job[field]
                job[field] = value
                with self.assertRaises(receipt.ReceiptError):
                    self.result()
                job[field] = original

    def test_wrong_commit_and_reruns_are_rejected(self):
        for field, value in (("head_sha", "0" * 40), ("run_attempt", 2)):
            with self.subTest(field=field):
                run = self.responses["actions/runs/2"]
                original = run[field]
                run[field] = value
                with self.assertRaises(receipt.ReceiptError):
                    self.result()
                run[field] = original

    def test_cancelled_unassigned_job_keeps_negative_evidence(self):
        self.responses["actions/runs/2"]["conclusion"] = "cancelled"
        self.mac_job().update({"runner_name": None, "runner_id": None, "labels": [],
                               "conclusion": "cancelled"})
        result = receipt.compare(self.get, SHA, TREE, TAG, 1, 2, NAME)
        self.assertFalse(result["verified"])
        self.assertEqual(result["mac"]["jobConclusion"], "cancelled")
        self.assertIsNone(result["mac"]["jobSeconds"])

    def test_failed_check_keeps_negative_evidence(self):
        self.responses["actions/runs/2"]["conclusion"] = "failure"
        self.mac_job()["conclusion"] = "failure"
        result = self.result()
        self.assertFalse(result["verified"])
        self.assertEqual(result["mac"]["jobConclusion"], "failure")

    def test_duplicate_identity_is_not_verified(self):
        path = "actions/jobs/102/logs"
        self.responses[path] += f"\nOPS39_IDENTITY {SHA} {SHA} {TREE} aarch64"
        self.assertFalse(self.result()["verified"])

    def test_recovers_sent_request_using_readback_without_posting_again(self):
        state = {"sha": SHA, "tree": TREE, "tag": TAG}
        records = {
            "mac": {"requestId": REQUEST_ID, "runnerName": NAME, "runnerLabel": LABEL},
            "hosted": {"requestId": REQUEST_ID},
        }
        for lane, run_id in (("hosted", 1), ("mac", 2)):
            record = records[lane]
            with (self.subTest(lane=lane),
                  patch.object(control, "api_get", self.get),
                  patch.object(control, "check_tag"),
                  patch.object(control, "load", return_value=record),
                  patch.object(control, "remember_run") as save,
                  patch.object(control, "api_post") as post):
                control.recover(state, lane, run_id)
                save.assert_called_once_with(lane, record, run_id, recover=True)
                post.assert_not_called()
                with self.assertRaises(receipt.ReceiptError):
                    control.recover(state, lane, 3 - run_id)

    def test_pre_register_requires_just_this_queued_unassigned_job(self):
        state = {"sha": SHA, "tree": TREE, "tag": TAG, "before": {}}
        record = {"requestId": REQUEST_ID, "runnerName": NAME, "runnerLabel": LABEL, "runId": 2}
        self.responses["actions/runs/2"]["status"] = "queued"
        self.mac_job().update({"runner_name": None, "status": "queued"})
        with (patch.object(control, "api_get", self.get),
              patch.object(control, "load", return_value=record),
              patch.object(control, "snapshot", return_value={}),
              patch.object(control, "pending_runs", return_value={2}) as pending,
              contextlib.redirect_stdout(StringIO())):
            control.pre_register(state)
            pending.return_value = {2, 91}
            with self.assertRaises(receipt.ReceiptError):
                control.pre_register(state)
            pending.return_value = {2}
            self.mac_job()["labels"] = [receipt.LABEL_PREFIX.rstrip("-")]
            with self.assertRaises(receipt.ReceiptError):
                control.pre_register(state)

    def test_pilot_receipt_entry_point_requires_the_registered_id(self):
        state = {"sha": SHA, "tree": TREE, "tag": TAG}
        mac = {"requestId": REQUEST_ID, "runnerName": NAME, "runnerLabel": LABEL, "runId": 2}
        local = {
            "before.json": state,
            "hosted.json": {"requestId": REQUEST_ID, "runId": 1},
            "mac.json": mac,
            "runner.json": {**mac, "runnerId": 45},
        }
        with (patch.object(sys, "argv", ["control.py", "receipt"]),
              patch.object(control.platform, "system", return_value="Darwin"),
              patch.object(control.platform, "machine", return_value="arm64"),
              patch.object(control, "check_tag"),
              patch.object(control, "api_get", self.get),
              patch.object(control, "load", side_effect=local.__getitem__),
              contextlib.redirect_stdout(StringIO()) as stdout,
              contextlib.redirect_stderr(StringIO())):
            self.assertEqual(control.main(), 0)
            self.assertTrue(json.loads(stdout.getvalue())["verified"])
            self.mac_job()["runner_id"] = 50
            self.assertEqual(control.main(), 1)
        with self.assertRaises(receipt.ReceiptError):
            receipt.compare(self.get, SHA, TREE, TAG, 1, 2, NAME)

    def test_confirm_runner_reads_back_offline_registration_before_recording(self):
        mac = {"requestId": REQUEST_ID, "runnerName": NAME, "runnerLabel": LABEL, "runId": 2}
        runner = {"id": 45, "name": NAME, "labels": [{"name": LABEL}], "status": "offline", "busy": False}
        state = {"sha": SHA, "tree": TREE, "tag": TAG, "before": {}}
        with (patch.object(control, "queued_mac", return_value=mac) as queue,
              patch.object(control, "api_get", return_value=runner) as get,
              patch.object(control, "save_record") as save,
              contextlib.redirect_stdout(StringIO())):
            control.confirm_runner(state, "45")
            queue.assert_called_once_with(state, exclude_runner_id=45)
            get.assert_called_once_with("actions/runners/45")
            save.assert_called_once_with("runner.json", {"runnerId": 45, "runnerName": NAME,
                                                        "runId": 2, "requestId": REQUEST_ID})
            runner["id"] = 50
            with self.assertRaises(receipt.ReceiptError):
                control.confirm_runner(state, "45")


class LiveCIRouting(unittest.TestCase):
    def test_snapshot_detects_disabled_current_workflow_and_close_without_clone(self):
        responses = {
            "": {"private": True, "full_name": receipt.REPO, "default_branch": "main",
                 "owner": {"login": "owner", "type": "User"}},
            "actions/permissions/fork-pr-workflows-private-repos": {"run_workflows_from_fork_pull_requests": False},
            "actions/variables?per_page=100": [{"variables": []}],
            "collaborators?affiliation=all&per_page=100": [[]],
            "actions/workflows/check.yml": {"path": ".github/workflows/check.yml", "state": "active"},
            "contents/.github/workflows/check.yml?ref=main": {"sha": SHA},
        }
        with (patch.object(control, "api_get", side_effect=lambda endpoint, **_: responses[endpoint]),
              patch.object(control, "runners", return_value=[]),
              patch.object(control, "pending_runs", return_value=set()),
              patch.object(control, "STATE", Path("/dev/null")),
              contextlib.redirect_stdout(StringIO())):
            state = {"before": control.snapshot()}
            self.assertEqual(control.closeread(state, ""), 0)
            responses["actions/workflows/check.yml"]["state"] = "disabled_manually"
            with self.assertRaises(receipt.ReceiptError):
                control.closeread(state, "")

    def test_offline_runner_is_explicitly_pending(self):
        runner = {"id": 45, "name": NAME, "labels": [{"name": LABEL}],
                  "status": "offline", "busy": False}
        with (patch.object(control, "STATE", Path("/dev/null")),
              patch.object(control, "runners", return_value=[runner]),
              patch.object(control, "pending_runs", return_value=set()),
              patch.object(control, "snapshot", return_value={}) as snapshot,
              contextlib.redirect_stdout(StringIO()) as output):
            self.assertEqual(control.closeread({"before": {}}, NAME), 3)
            snapshot.assert_called_once_with(exclude_id=45)
            self.assertIn("45", output.getvalue())


class DispatchState(unittest.TestCase):
    def setUp(self):
        try:
            directory = tempfile.TemporaryDirectory()
        except (PermissionError, FileNotFoundError):
            self.skipTest("sandbox disallows a temporary directory")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        state = patch.object(control, "STATE", self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_interrupted_write_leaves_final_name_unused(self):
        def interrupt(data, file, **kwargs):
            file.write("{")
            raise OSError("simulated interrupted write")

        with patch.object(control.json, "dump", side_effect=interrupt), self.assertRaises(OSError):
            control.save_record("hosted.json", {"runId": 1})
        self.assertEqual(list(self.root.iterdir()), [])
        control.save_record("hosted.json", {"runId": 1})
        with self.assertRaises(FileExistsError):
            control.save_record("hosted.json", {"runId": 2})
        self.assertEqual(json.loads((self.root / "hosted.json").read_text()), {"runId": 1})

    def test_readback_repairs_partial_but_keeps_valid_record(self):
        record = {"requestId": REQUEST_ID}
        path = self.root / "hosted.json"
        path.write_bytes(b'{"runId":')
        with contextlib.redirect_stdout(StringIO()):
            control.remember_run("hosted", record, 1, recover=True)
            control.remember_run("hosted", record, 1, recover=True)
            with self.assertRaises(receipt.ReceiptError):
                control.remember_run("hosted", record, 9, recover=True)
        self.assertEqual(json.loads(path.read_text()), {**record, "runId": 1})
        self.assertEqual([file.read_bytes() for file in self.root.glob("hosted.json.partial-*")],
                         [b'{"runId":'])


class NetworkProbe(unittest.TestCase):
    def test_guest_reads_id_from_registration_for_the_expected_name(self):
        content = json.dumps({"agentId": 45, "agentName": NAME})
        with patch("builtins.open", mock_open(read_data=content)) as opened:
            self.assertEqual(probe.registration_id(NAME), 45)
            opened.assert_called_with(".runner", encoding="utf-8-sig")
            with self.assertRaises(ValueError):
                probe.registration_id("other")

    def test_confirmation_requires_root_read_only_file_for_this_clone(self):
        path = "/private/tmp/ops39-confirm.xyzAB123"
        data = {"runnerId": 45, "runnerName": NAME, "runId": 2, "requestId": REQUEST_ID}
        for uid, permissions, name, valid in (
            (0, 0o444, NAME, True),
            (501, 0o444, NAME, False),
            (0, 0o644, NAME, False),
            (0, 0o444, "other", False),
        ):
            with self.subTest(uid=uid, permissions=permissions, name=name):
                file = StringIO(json.dumps({**data, "runnerName": name}))
                with (patch.object(probe.os, "open", return_value=9) as opened,
                      patch.object(file, "fileno", return_value=9),
                      patch.object(probe.os, "fdopen", return_value=file),
                      patch.object(probe.os, "fstat",
                                   return_value=SimpleNamespace(st_mode=stat.S_IFREG | permissions,
                                                                st_uid=uid))):
                    if valid:
                        self.assertEqual(probe.confirmed_runner(path, NAME), (2, 45))
                    else:
                        with self.assertRaises(ValueError):
                            probe.confirmed_runner(path, NAME)
                    opened.assert_called_once_with(path, probe.os.O_RDONLY | probe.os.O_NOFOLLOW
                                                  | probe.os.O_NONBLOCK)
        with self.assertRaises(ValueError):
            probe.confirmed_runner("45", NAME)

    def test_apt_blocks_default_host_specific_and_both_auto_config_spellings(self):
        permitted = ['Acquire::http::Proxy "";', 'Acquire::https::Proxy::github.com "DIRECT";']
        probe.check_apt(permitted)
        for key in ("Proxy", "Proxy::ports.ubuntu.com", "Proxy-Auto-Detect", "ProxyAutoDetect"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                probe.check_apt([f'Acquire::https::{key} "fixture";'])

    def test_empty_env_passes_and_proxy_does_not(self):
        with patch.dict(probe.os.environ, {"HTTPS_PROXY": ""}, clear=True):
            probe.check_proxy_env()
            probe.check_system_env(['https_proxy=""'])
        with patch.dict(probe.os.environ, {"https_proxy": "fixture"}, clear=True):
            with self.assertRaises(ValueError):
                probe.check_proxy_env()
            with self.assertRaises(ValueError):
                probe.check_system_env([' HTTPS_PROXY=fixture'])

    def test_only_private_nonoverlapping_ip(self):
        self.assertEqual(probe.private_ip("192.168.10.7"), "192.168.10.7")
        for address in ("192.168.5.2", "127.0.0.1", "203.0.113.4", "fe80::1"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                probe.private_ip(address)
        probe.check_host_ips(["127.0.0.1", "192.168.10.7"])
        with self.assertRaises(ValueError):
            probe.check_host_ips(["127.0.0.1", "203.0.113.4"])

    def test_real_socket_distinguishes_accepted_and_refused(self):
        stamp = "synthetic-probe-id"
        with contextlib.ExitStack() as cleanup:
            try:
                server = cleanup.enter_context(socket.socket())
                server.bind(("127.0.0.1", 0))
            except OSError as error:
                if error.errno in (errno.EPERM, errno.EACCES):
                    self.skipTest("sandbox disallows a loopback socket")
                raise
            port = server.getsockname()[1]
            with contextlib.redirect_stdout(StringIO()):
                probe.check("127.0.0.1", port, stamp, blocked=True)
            server.listen(1)

            def answer():
                with server.accept()[0] as client:
                    client.sendall((stamp + "\n").encode("ascii"))

            thread = threading.Thread(target=answer, daemon=True)
            thread.start()
            with contextlib.redirect_stdout(StringIO()):
                probe.check("127.0.0.1", port, stamp, blocked=False)
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            with self.assertRaises(ValueError):
                probe.check("127.0.0.1", port, stamp, blocked=True)

if __name__ == "__main__":
    unittest.main()
