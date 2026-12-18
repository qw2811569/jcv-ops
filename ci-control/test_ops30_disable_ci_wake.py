#!/usr/bin/env python3
"""Exercise the operator script with an isolated systemctl on PATH."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("ops30-disable-ci-wake.sh")
TIMER = "jcv-ci-wake.timer"
SERVICE = "jcv-ci-wake.service"
MUTATIONS = {"stop", "start", "disable", "enable", "mask", "daemon-reload"}
requires_linux_tools = unittest.skipIf(
    sys.platform == "darwin",
    "macOS: Bash 3.2 lacks exec {fd} and BSD mv lacks -T; the operator script runs on Linux only",
)
FAKE_SYSTEMCTL = """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

scope, verb, *args = sys.argv[1:]
assert scope == "--user", scope
root = Path(os.environ["XDG_CONFIG_HOME"])
state_file = root / "manager.json"
state = json.loads(state_file.read_text())
timer = "jcv-ci-wake.timer"
service = "jcv-ci-wake.service"
unit_file = root / "systemd/user" / timer
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps([verb, *args]) + "\\n")

if verb == "show":
    if "--value" in args:
        unit, prop, _ = args
        if unit == service:
            assert prop == "--property=ActiveState"
            print(state["service"])
        else:
            assert unit == timer
            print({
                "--property=UnitFileState": (
                    "masked" if unit_file.is_symlink() else state["enabled"]
                ),
                "--property=LoadState": state["load"],
                "--property=ActiveState": state["active"],
                "--property=FragmentPath": str(unit_file),
            }[prop])
    else:
        print("Id=" + timer)
elif verb == "list-timers":
    assert args == ["--all", "--no-pager", timer], args
    print("Timer snapshot")
elif verb == state.get("fail"):
    sys.exit(8)
elif verb == "stop":
    assert args in ([timer], [timer, service]), args
    state["active"] = "inactive"
    if service in args:
        state["service"] = "inactive"
elif verb == "start":
    assert args == [timer] and state["load"] == "loaded", args
    state["active"] = "active"
elif verb == "disable":
    assert args == [timer] and unit_file.is_file(), args
    state["enabled"] = "disabled"
elif verb == "enable":
    assert args == [timer] and unit_file.is_file(), args
    state["enabled"] = "enabled"
elif verb == "mask":
    assert args == [timer], args
    # A regular local definition would cause systemctl mask to fail with EEXIST.
    unit_file.symlink_to("/dev/null")
elif verb == "daemon-reload":
    assert not args, args
    state["load"] = "masked" if unit_file.is_symlink() else "loaded"
else:
    sys.exit(f"unexpected systemctl call: {verb} {args}")

if verb not in {"show", "list-timers"}:
    state_file.write_text(json.dumps(state))
"""


class DisableWake(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.unit = self.root / "systemd/user" / TIMER
        self.unit.parent.mkdir(parents=True)
        self.original = "[Timer]\nOnBootSec=60\n[Install]\nWantedBy=timers.target\n"
        self.unit.write_text(self.original)
        self.unit.chmod(0o644)
        self.snapshot = self.root / "systemd/ops30-ci-wake-backup"
        self.state_file = self.root / "manager.json"
        self.calls = self.root / "calls.jsonl"
        self.change_state(enabled="enabled", active="active", load="loaded", service="activating")
        fake = self.root / "systemctl"
        fake.write_text(FAKE_SYSTEMCTL)
        fake.chmod(0o700)
        self.env = {
            **os.environ,
            "XDG_CONFIG_HOME": str(self.root),
            "PATH": f"{self.root}:{os.environ['PATH']}",
        }

    def change_state(self, **fields):
        state = json.loads(self.state_file.read_text()) if self.state_file.exists() else {}
        state.update(fields)
        self.state_file.write_text(json.dumps(state))

    def run_script(self, *args, code=0, last=None):
        self.calls.write_text("")
        result = subprocess.run(
            ["bash", str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if last:
            self.assertEqual(result.stdout.splitlines()[-1], last)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        return result, calls

    def verify_mutations(self, calls, expected):
        self.assertEqual([call for call in calls if call[0] in MUTATIONS], expected)

    def test_check_only_reads(self):
        _, calls = self.run_script("--check", last="CHECK_OK")
        self.assertEqual([call[0] for call in calls], ["show", "list-timers"])
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(self.unit.read_text(), self.original)

    def test_apply_requires_yes_before_reading(self):
        result, calls = self.run_script("--apply", code=1)
        self.assertEqual(calls, [])
        self.assertIn("--apply requires --yes", result.stderr)
        self.assertFalse(self.snapshot.exists())

    @requires_linux_tools
    def test_apply_and_rollback_are_idempotent(self):
        _, calls = self.run_script("--apply", "--yes", last="APPLY_OK timer=masked:inactive")
        self.verify_mutations(calls, [
            ["stop", TIMER, SERVICE], ["disable", TIMER], ["mask", TIMER], ["daemon-reload"],
        ])
        self.assertEqual(str(self.unit.readlink()), "/dev/null")
        self.assertEqual((self.snapshot / "timer").read_text(), self.original)
        _, calls = self.run_script("--apply", "--yes", last="APPLY_OK timer=masked:inactive")
        self.verify_mutations(calls, [])

        _, calls = self.run_script("--rollback", last="ROLLBACK_OK timer=enabled:active")
        self.verify_mutations(calls, [["daemon-reload"], ["enable", TIMER], ["start", TIMER]])
        self.assertEqual(self.unit.read_text(), self.original)
        self.assertEqual(self.unit.stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.snapshot.exists())
        _, calls = self.run_script("--rollback", last="ROLLBACK_OK timer=enabled:active snapshot=absent")
        self.verify_mutations(calls, [])

    @requires_linux_tools
    def test_disabled_inactive_baseline_stays_disabled(self):
        self.change_state(enabled="disabled", active="inactive", service="inactive")
        self.run_script("--apply", "--yes")
        _, calls = self.run_script("--rollback", last="ROLLBACK_OK timer=disabled:inactive")
        self.verify_mutations(calls, [["daemon-reload"]])

    @requires_linux_tools
    def test_can_resume_when_mask_fails_after_disable(self):
        self.change_state(fail="mask")
        self.run_script("--apply", "--yes", code=8)
        self.assertFalse(self.unit.exists())
        self.assertTrue(self.snapshot.is_dir())
        self.change_state(fail=None)
        _, calls = self.run_script("--apply", "--yes", last="APPLY_OK timer=masked:inactive")
        self.verify_mutations(calls, [["mask", TIMER], ["daemon-reload"]])

    @requires_linux_tools
    def test_can_resume_when_rollback_enable_fails(self):
        self.run_script("--apply", "--yes")
        self.change_state(fail="enable")
        self.run_script("--rollback", code=8)
        self.assertEqual(self.unit.read_text(), self.original)
        self.assertTrue(self.snapshot.is_dir())
        self.change_state(fail=None)
        self.run_script("--rollback", last="ROLLBACK_OK timer=enabled:active")

    @requires_linux_tools
    def test_snapshot_does_not_take_over_preexisting_mask(self):
        self.unit.unlink()
        self.unit.symlink_to("/dev/null")
        self.change_state(enabled="disabled", active="inactive", load="masked")
        _, calls = self.run_script("--apply", "--yes", code=1)
        self.verify_mutations(calls, [])
        _, calls = self.run_script("--rollback", code=1)
        self.verify_mutations(calls, [])
        self.assertEqual(str(self.unit.readlink()), "/dev/null")
        self.assertFalse(self.snapshot.exists())

    @requires_linux_tools
    def test_rollback_rejects_changed_timer(self):
        self.run_script("--apply", "--yes")
        self.unit.unlink()
        self.unit.write_text(self.original + "# external edit\n")
        _, calls = self.run_script("--rollback", code=1)
        self.verify_mutations(calls, [])
        self.assertTrue(self.snapshot.is_dir())
        self.assertTrue(self.unit.read_text().endswith("# external edit\n"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
