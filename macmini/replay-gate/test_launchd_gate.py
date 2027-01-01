#!/usr/bin/env python3
"""Subprocess tests for launchd_gate.py using fake launchctl/log executables only."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "launchd_gate.py"
STRIP_KEYS = (
    "StartInterval",
    "StartCalendarInterval",
    "KeepAlive",
    "WatchPaths",
    "QueueDirectories",
)
TIMEOUT_HINT = "可能在等本人按『允許』，請到 mac-mini 螢幕前看"


# Frozen origin/main parser for comparing jobs without a timeout wrapper.
GATE = runpy.run_path(str(SCRIPT))
INTERP_RE = GATE["INTERP_RE"]
GateStop = GATE["GateStop"]


def _legacy_find_prog_idx(argv):
    if not INTERP_RE.match(Path(argv[0]).name):
        return 0
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            if i + 1 < len(argv):
                return i + 1
            break
        if tok in ("-W", "-X", "-o"):
            i += 2
            continue
        if tok in ("-c", "-m"):
            raise GateStop("BAD_PLIST", "ProgramArguments 使用 -c/-m，無法對應程式檔。")
        if tok.startswith("-"):
            i += 1
            continue
        return i
    raise GateStop("BAD_PLIST", "找不到直譯器要執行的程式檔參數。")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot_tree(root: Path):
    entries = {}
    root = Path(root)
    if root.is_symlink():
        return {".": ("symlink", os.readlink(root))}
    if root.is_file():
        return {".": ("file", sha256_file(root))}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur = Path(dirpath)
        entries[cur.relative_to(root).as_posix()] = ("dir", "")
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
                    entries[rel] = ("file", sha256_file(full))
                else:
                    entries[rel] = ("other", str(stat.S_IFMT(mode)))
    return entries


FAKE_LAUNCHCTL_CODE = """#!{python}
import json
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
import time

CFG_PATH = Path({cfg_path!r})
STATE_PATH = Path({state_path!r})


def load_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    cfg = load_json(CFG_PATH, {{"mode": "normal"}})
    state = load_json(STATE_PATH, {{"loaded": {{}}, "events": [], "captured_plists": [], "sigint_sent": False}})
    args = sys.argv[1:]
    state["events"].append(args)
    mode = cfg.get("mode", "normal")

    if not args:
        save_json(STATE_PATH, state)
        sys.stderr.write("missing subcommand\\n")
        return 1

    cmd = args[0]
    if cmd == "bootstrap":
        domain, plist_path = args[1], args[2]
        if mode == "bootstrap_fail":
            save_json(STATE_PATH, state)
            sys.stderr.write("Bootstrap failed: 5: Input/output error\\n")
            return 5
        doc = plistlib.loads(Path(plist_path).read_bytes())
        state["captured_plists"].append(doc)
        label = doc["Label"]
        service = "{{}}/{{}}".format(domain, label)
        if mode in ("hang", "sigint"):
            state["loaded"][service] = {{
                "plist": plist_path,
                "runs": 0,
                "state": "running",
                "exit_code": None,
            }}
            save_json(STATE_PATH, state)
            return 0
        if mode == "bootstrap_hang":
            state["loaded"][service] = {{
                "plist": plist_path,
                "runs": 0,
                "state": "running",
                "exit_code": None,
            }}
            save_json(STATE_PATH, state)
            ready = cfg.get("ready_path")
            if ready:
                Path(ready).write_text("ready", encoding="utf-8")
            time.sleep(30)
            return 0
        out_path = Path(doc["StandardOutPath"])
        err_path = Path(doc["StandardErrorPath"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        if "EnvironmentVariables" in doc:
            env = dict(doc["EnvironmentVariables"])
            if "PATH" not in env:
                env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
        cwd = doc.get("WorkingDirectory") or None
        with open(out_path, "wb") as fout, open(err_path, "wb") as ferr:
            proc = subprocess.run(doc["ProgramArguments"], env=env, cwd=cwd, stdout=fout, stderr=ferr)
        state["loaded"][service] = {{
            "plist": plist_path,
            "runs": 1,
            "state": "not running",
            "exit_code": proc.returncode,
        }}
        save_json(STATE_PATH, state)
        return 0

    if cmd == "print":
        service = args[1]
        if mode == "print_error":
            save_json(STATE_PATH, state)
            sys.stderr.write("internal error\\n")
            return 1
        if mode == "sigint" and not state.get("sigint_sent"):
            state["sigint_sent"] = True
            save_json(STATE_PATH, state)
            os.kill(os.getppid(), signal.SIGINT)
            sys.stdout.write(service + " = {{\\n\\tstate = running\\n\\truns = 0\\n}}\\n")
            return 0
        save_json(STATE_PATH, state)
        info = state["loaded"].get(service)
        if info is None:
            sys.stderr.write("Could not find service \\"{{}}\\"\\n".format(service))
            return 113
        lines = [
            service + " = {{",
            "\\tstate = {{}}".format(info["state"]),
            "\\truns = {{}}".format(info["runs"]),
        ]
        if info["exit_code"] is not None:
            lines.append("\\tlast exit code = {{}}".format(info["exit_code"]))
        lines.append("}}")
        sys.stdout.write("\\n".join(lines) + "\\n")
        return 0

    if cmd == "bootout":
        service = args[1]
        if mode == "bootout_fail":
            save_json(STATE_PATH, state)
            sys.stderr.write("Boot-out failed: 5: Input/output error\\n")
            return 1
        existed = state["loaded"].pop(service, None) is not None
        save_json(STATE_PATH, state)
        return 0 if existed else 3

    save_json(STATE_PATH, state)
    sys.stderr.write("unexpected launchctl subcommand: {{}}\\n".format(cmd))
    return 1


if __name__ == "__main__":
    sys.exit(main())
"""

FAKE_LOG_CODE = """#!{python}
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

CFG_PATH = Path({cfg_path!r})
STATE_PATH = Path({state_path!r})
EXPECTED_PRED = 'process == "kernel" AND eventMessage CONTAINS "System Policy:" AND eventMessage CONTAINS "deny("'


def main():
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8")) if CFG_PATH.exists() else {{}}
    args = sys.argv[1:]
    STATE_PATH.write_text(json.dumps({{"args": args}}, ensure_ascii=False), encoding="utf-8")
    if "show" not in args or "--start" not in args or "--predicate" not in args:
        sys.stderr.write("missing required log show flags\\n")
        return 64
    start_idx = args.index("--start")
    pred_idx = args.index("--predicate")
    if start_idx + 1 >= len(args) or pred_idx + 1 >= len(args):
        sys.stderr.write("missing option value\\n")
        return 64
    start_val = args[start_idx + 1]
    pred_val = args[pred_idx + 1]
    try:
        start_dt = datetime.strptime(start_val, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        sys.stderr.write("invalid --start format\\n")
        return 64
    now = datetime.now()
    if start_dt > now or start_dt < now - timedelta(minutes=5):
        sys.stderr.write("--start out of allowed window\\n")
        return 64
    if pred_val != EXPECTED_PRED:
        sys.stderr.write("unexpected --predicate\\n")
        return 64
    if cfg.get("mode") == "fail":
        sys.stderr.write("log show failed\\n")
        return 1
    lines = cfg.get("lines", [])
    if lines:
        sys.stdout.write("\\n".join(lines) + "\\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def write_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


class LaunchdGateTest(unittest.TestCase):
    def setUp(self):
        self.gate_setup = ""
        tmp = tempfile.TemporaryDirectory(prefix="jo71-launchd-gate-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workdir = self.root / "work"
        self.workdir.mkdir()
        self.receipts = self.root / "receipts"
        self.receipts.mkdir()
        self.ctl_cfg = self.root / "launchctl_cfg.json"
        self.ctl_state = self.root / "launchctl_state.json"
        self.log_cfg = self.root / "log_cfg.json"
        self.log_state = self.root / "log_state.json"
        self.launchctl = write_executable(
            self.root / "fake_launchctl",
            FAKE_LAUNCHCTL_CODE.format(
                python=sys.executable,
                cfg_path=str(self.ctl_cfg),
                state_path=str(self.ctl_state),
            ),
        )
        self.log_bin = write_executable(
            self.root / "fake_log",
            FAKE_LOG_CODE.format(
                python=sys.executable,
                cfg_path=str(self.log_cfg),
                state_path=str(self.log_state),
            ),
        )
        self.set_launchctl_mode("normal")
        self.set_log_cfg("ok", [])
        self.interp = self.make_interp(self.root / "bin_a" / "python3", "interp-a")
        self.prog = self.make_prog(
            self.root / "app" / "prog.py",
            "import sys\nfor i in range(30):\n    print('line-%02d' % i)\n",
        )
        self.label = "local.jcv.sample-job"
        self.plist = self.root / "sample.plist"
        self.write_plist(self.plist)

    def make_interp(self, path: Path, tag: str) -> Path:
        code = "#!{python}\n# {tag}\nimport os, sys\nos.execv({real!r}, [{real!r}] + sys.argv[1:])\n".format(
            python=sys.executable,
            tag=tag,
            real=sys.executable,
        )
        return write_executable(path, code)

    def make_prog(self, path: Path, body: str) -> Path:
        return write_executable(path, body)

    def set_launchctl_mode(self, mode: str, **extra):
        payload = {"mode": mode}
        payload.update(extra)
        self.ctl_cfg.write_text(json.dumps(payload), encoding="utf-8")

    def set_log_cfg(self, mode: str, lines):
        self.log_cfg.write_text(json.dumps({"mode": mode, "lines": list(lines)}), encoding="utf-8")

    def read_ctl_state(self):
        return json.loads(self.ctl_state.read_text(encoding="utf-8"))

    def write_plist(self, path: Path, prog_args=None, env=None, workdir=None, label=None):
        if prog_args is None:
            prog_args = [str(self.interp), "-I", "-B", str(self.prog)]
        if env is None:
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TZ": "Asia/Taipei"}
        if workdir is None:
            workdir = str(self.workdir)
        doc = {
            "Label": label or self.label,
            "ProgramArguments": list(prog_args),
            "EnvironmentVariables": dict(env),
            "WorkingDirectory": workdir,
            "StartInterval": 900,
            "StartCalendarInterval": {"Hour": 9, "Minute": 0},
            "KeepAlive": True,
            "WatchPaths": [str(self.workdir)],
            "QueueDirectories": [str(self.workdir)],
            "RunAtLoad": False,
            "StandardOutPath": str(self.root / "orig.out"),
            "StandardErrorPath": str(self.root / "orig.err"),
        }
        path.write_bytes(plistlib.dumps(doc))
        return doc

    def run_gate(self, *args):
        entry = [str(SCRIPT)]
        if self.gate_setup:
            # Simulate changes to the system Perl only in the gate process.
            code = (
                "import sys\nsys.path.insert(0, sys.argv[1])\nimport launchd_gate as gate\n"
                + self.gate_setup + "\nsys.exit(gate.main(sys.argv[2:]))"
            )
            entry = ["-c", code, str(HERE)]
        return subprocess.run(
            [sys.executable, "-I", "-B"] + entry + list(args),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def run_try(self, *extra_args, plist=None, receipts=None, program=None, timeout=10):
        cmd = [
            "try",
            "--plist", str(plist or self.plist),
            "--receipts", str(receipts or self.receipts),
            "--timeout", str(timeout),
            "--launchctl", str(self.launchctl),
            "--log-bin", str(self.log_bin),
        ]
        if program is not None:
            cmd += ["--program", str(program)]
        cmd += list(extra_args)
        return self.run_gate(*cmd)

    def run_check(self, plist=None, receipts=None, max_age_days=7, extra=()):
        cmd = [
            "check",
            "--plist", str(plist or self.plist),
            "--receipts", str(receipts or self.receipts),
            "--max-age-days", str(max_age_days),
        ] + list(extra)
        return self.run_gate(*cmd)

    def single_receipt_path(self, label=None) -> Path:
        label_dir = self.receipts / (label or self.label)
        files = sorted(label_dir.glob("*.json"))
        self.assertEqual(len(files), 1, "expected 1 receipt in {}, got {}".format(label_dir, files))
        return files[0]

    def read_receipt(self, label=None):
        return json.loads(self.single_receipt_path(label).read_text(encoding="utf-8"))

    def stop_code(self, proc) -> str:
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        line = proc.stdout.strip().splitlines()[-1]
        self.assertTrue(line.startswith("GATE_STOP "), line)
        parts = line.split()
        self.assertGreaterEqual(len(parts), 3, line)
        return parts[1]

    def test_try_success_temp_plist_and_check_ok(self):
        proc = self.run_try("--extra", "--check-only")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        state = self.read_ctl_state()
        self.assertEqual(state["loaded"], {})
        self.assertEqual(len(state["captured_plists"]), 1)
        captured = state["captured_plists"][0]
        self.assertTrue(captured["Label"].startswith("local.jcv.launchd-try."))
        self.assertIs(captured["RunAtLoad"], True)
        for key in STRIP_KEYS:
            self.assertNotIn(key, captured)
        self.assertEqual(
            captured["ProgramArguments"],
            [str(self.interp), "-I", "-B", str(self.prog), "--check-only"],
        )
        self.assertEqual(captured["EnvironmentVariables"]["TZ"], "Asia/Taipei")
        self.assertEqual(captured["WorkingDirectory"], str(self.workdir))
        self.assertNotEqual(captured["StandardOutPath"], str(self.root / "orig.out"))
        self.assertNotEqual(captured["StandardErrorPath"], str(self.root / "orig.err"))

        rec = self.read_receipt()
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["exit_code"], 0)
        self.assertIs(rec["unloaded"], True)
        self.assertEqual(rec["system_denied"], [])
        self.assertEqual(rec["extra_args"], ["--check-only"])
        self.assertEqual(rec["env_names"], ["PATH", "TZ"])
        self.assertEqual(rec["interpreter_sha256"], sha256_file(self.interp))
        self.assertEqual(rec["program_sha256"], sha256_file(self.prog))
        # The pre-wrapper v1 receipt name must remain byte-for-byte identical.
        doc = plistlib.loads(self.plist.read_bytes())
        legacy = {
            "program_arguments": doc["ProgramArguments"],
            "environment": sorted(doc["EnvironmentVariables"].items()),
            "working_directory": doc["WorkingDirectory"],
            "interpreter_sha256": sha256_file(self.interp),
            "program_sha256": sha256_file(self.prog),
            "macos_version": rec["macos_version"],
        }
        blob = json.dumps(legacy, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(self.single_receipt_path().stem, hashlib.sha256(blob.encode()).hexdigest())
        self.assertEqual(len(rec["output_tail"]), 20)
        self.assertEqual(rec["output_tail"][0], "line-10")
        self.assertEqual(rec["output_tail"][-1], "line-29")

        before = snapshot_tree(self.root)
        chk = self.run_check()
        after = snapshot_tree(self.root)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertTrue(chk.stdout.strip().startswith("GATE_OK"), chk.stdout)
        self.assertEqual(before, after, "check must be strictly read-only")

        skip_chk = self.run_check(extra=("--skip",))
        self.assertEqual(skip_chk.returncode, 2, skip_chk.stdout + skip_chk.stderr)

    def test_perl_timeout_preserves_argv_and_checks_receipt(self):
        for suffix in ("", ' or die "exec: $!\\n";'):
            for separator in ([], ["--"]):
                with self.subTest(suffix=suffix, separator=separator):
                    args = ["/usr/bin/perl", "-e", "alarm 5400; exec @ARGV" + suffix]
                    args += separator + [str(self.interp), "-I", "-B", str(self.prog), "arg"]
                    self.write_plist(self.plist, prog_args=args)
                    proc = self.run_try()
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    captured = self.read_ctl_state()["captured_plists"][-1]
                    self.assertEqual(captured["ProgramArguments"], args)
                    chk = self.run_check()
                    self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

    def test_perl_timeout_detects_each_file_change(self):
        args = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV or die $!", "--",
                str(self.interp), str(self.prog)]
        self.write_plist(self.plist, prog_args=args)
        proc = self.run_try()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        original = self.prog.read_bytes()
        self.make_prog(self.prog, "print('changed')\n")
        self.assertEqual(self.stop_code(self.run_check()), "PROGRAM_CHANGED")
        self.prog.write_bytes(original)
        self.make_interp(self.interp, "interp-b")
        self.assertEqual(self.stop_code(self.run_check()), "INTERPRETER_CHANGED")
        self.make_interp(self.interp, "interp-a")
        self.assertEqual(self.run_check().returncode, 0)
        self.gate_setup = """
sha = gate._sha256_file
gate._sha256_file = lambda path, *a: (
    '0' * 64 if path == '/usr/bin/perl' else sha(path, *a))
"""
        self.assertEqual(self.stop_code(self.run_check()), "INTERPRETER_CHANGED")

    def test_perl_timeout_requires_executable_interpreter(self):
        args = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV", str(self.interp), str(self.prog)]
        self.write_plist(self.plist, prog_args=args)
        self.interp.chmod(0o644)
        for proc in (self.run_try(), self.run_check()):
            self.assertEqual(self.stop_code(proc), "INTERPRETER_MISSING")
        self.assertFalse(self.ctl_state.exists())

    def test_unwrapped_program_index_matches_original(self):
        def result(parser, args):
            try:
                return parser(args)
            except GateStop as exc:
                return exc.code, exc.msg

        for args in (
            ["/app/job", "-v"], ["/bin/bash", "-e", "/job"],
            ["/usr/bin/perl", "-W", "/job.pl", "/data"],
            ["/usr/bin/perl", "-X", "/job.pl"], ["/usr/bin/perl", "-wE", "/job.pl"],
            ["/bin/sh", "-o", "errexit", "/job"], ["/bin/sh", "--"],
            ["/bin/node", "--require", "/pre.cjs", "/job.cjs"],
            ["/bin/python3", "-I", "-B", "/job.py"], ["/bin/python3.14", "--", "/job.py"],
            ["/bin/python3", "-c", "pass"], ["/bin/python", "-m", "module"],
        ):
            with self.subTest(args=args):
                self.assertEqual(result(GATE["_find_prog_idx"], args), result(_legacy_find_prog_idx, args))

    def test_unwrapped_perl_warning_flag_accepts_old_receipt(self):
        job = self.make_prog(self.root / "job.pl", 'print "original";')
        data = self.root / "input.csv"
        data.write_text("input")
        self.write_plist(self.plist, prog_args=["/usr/bin/perl", "-W", str(job), str(data)])
        self.gate_setup = """
from test_launchd_gate import _legacy_find_prog_idx
gate._find_prog_idx = _legacy_find_prog_idx
"""
        proc = self.run_try()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.read_receipt()["program_sha256"], sha256_file(data))
        self.gate_setup = ""
        chk = self.run_check()
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

    def test_perl_timeout_supported_interpreters(self):
        prefix = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV or die $!", "--"]
        for name, flags in (
            ("python", []), ("python3", ["-I"]), ("python3", ["-I", "-B"]),
            ("python3.14", ["-I", "-B"]), ("python3", ["-IB", "-SEsuO"]),
            ("node", []), ("sh", []), ("bash", []), ("zsh", []),
        ):
            with self.subTest(name=name, flags=flags):
                args = prefix + ["/bin/" + name] + flags + [str(self.prog), "--arg"]
                self.assertEqual(GATE["_program_indices"](args), (4, 5 + len(flags)))

    def test_perl_timeout_rejects_node_require(self):
        node = self.make_interp(self.root / "node", "node")
        preload = self.make_prog(self.root / "preload.cjs", "")
        job = self.make_prog(self.root / "job.cjs", "console.log(1)")
        args = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV", "--",
                str(node), "--require", str(preload), str(job)]
        self.write_plist(self.plist, prog_args=args)
        self.assertEqual(self.stop_code(self.run_try()), "BAD_PLIST")
        job.write_text("console.log(2)")
        self.assertEqual(self.stop_code(self.run_check()), "BAD_PLIST")
        self.assertFalse(self.ctl_state.exists())

    def test_perl_timeout_rejects_unsupported_interpreters_and_flags(self):
        prefix = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV"]
        for inner in (
            ["perl"], ["ruby"], ["dash"], ["ksh"], ["python-alt"],
            ["node", "--"], ["sh", "-e"], ["bash", "-x"], ["zsh", "-f"],
            ["python3", "-"], ["python3", "--"], ["python3", "-IBx"],
            ["python3", "-W", "ignore"], ["python3", "-X", "dev"],
            ["python3", "-m"], ["python3", "-c"],
        ):
            with self.subTest(inner=inner):
                args = prefix + ["/bin/" + inner[0]] + inner[1:] + [str(self.prog)]
                self.write_plist(self.plist, prog_args=args)
                for proc in (self.run_try(), self.run_check()):
                    self.assertEqual(self.stop_code(proc), "BAD_PLIST")
                    self.assertIn("限時開頭", proc.stdout)
        self.assertFalse(self.ctl_state.exists())

    def test_perl_timeout_override_replaces_only_program(self):
        prefix = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV", "--", str(self.interp), "-I"]
        self.write_plist(self.plist, prog_args=prefix + [str(self.prog), "arg"])
        alt = self.make_prog(self.root / "alt.py", "print('override')\n")
        proc = self.run_try("--extra", "--test", program=alt)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        captured = self.read_ctl_state()["captured_plists"][0]
        self.assertEqual(captured["ProgramArguments"], prefix + [str(alt), "arg", "--test"])
        self.assertEqual(self.read_receipt()["output_tail"], ["override"])
        self.assertEqual(self.stop_code(self.run_check()), "PROGRAM_CHANGED")

    def test_perl_timeout_denials_include_resolved_interpreter(self):
        real = self.interp.with_name("custom-runtime")
        self.interp.rename(real)
        self.interp.symlink_to(real)
        args = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV", str(self.interp), str(self.prog)]
        self.write_plist(self.plist, prog_args=args)
        self.gate_setup = """
realpath = gate.os.path.realpath
gate.os.path.realpath = lambda path: (
    '/usr/bin/perl-runtime' if path == '/usr/bin/perl' else realpath(path))
"""
        denied = ["System Policy: {}(42) deny(1) file-read-data /tmp/x".format(name)
                  for name in ("perl", "perl-runtime", real.name)]
        self.set_log_cfg("ok", denied)
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.read_receipt()["system_denied"], denied)
        self.assertEqual(self.stop_code(self.run_check()), "RECEIPT_DENIED")

    def test_perl_timeout_rejects_other_code_and_missing_paths(self):
        prefix = ["/usr/bin/perl", "-e", "alarm 60; exec @ARGV"]
        target = [str(self.interp), str(self.prog)]
        for args in (
            prefix[:2] + ["exec @ARGV"] + target,
            prefix[:2] + ["alarm 1.5; exec @ARGV"] + target,
            prefix[:2] + ["alarm 60; exec @ARGV or die $!; exit 0"] + target,
            prefix[:2] + [str(self.prog)] + target,
            ["/other/perl"] + prefix[1:] + target,
            prefix, prefix + ["--"], prefix + [str(self.interp)],
            prefix + ["python3", str(self.prog)],
            prefix + [str(self.prog), str(self.prog)],
            prefix + [str(self.interp), "relative.py"],
            prefix + prefix + target,
        ):
            with self.subTest(args=args):
                self.write_plist(self.plist, prog_args=args)
                for proc in (self.run_try(), self.run_check()):
                    self.assertEqual(self.stop_code(proc), "BAD_PLIST")
        self.assertFalse(self.ctl_state.exists())

    def test_try_exit_zero_with_deny_fails(self):
        deny_line = "2026-12-26 17:10:01.000 Df kernel[0:1] (Sandbox) System Policy: Python(4321) deny(1) file-read-data /Volumes/ext/secret"
        self.set_log_cfg("ok", [deny_line])
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertEqual(rec["exit_code"], 0)
        self.assertEqual(len(rec["system_denied"]), 1)
        self.assertIn("deny(1)", rec["system_denied"][0])
        chk = self.run_check()
        self.assertEqual(self.stop_code(chk), "RECEIPT_DENIED")

    def test_try_nonzero_exit_fails(self):
        self.make_prog(self.prog, "import sys\nprint('failing')\nsys.exit(3)\n")
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertEqual(rec["exit_code"], 3)
        self.assertIs(rec["unloaded"], True)

    def test_try_timeout_unloads_and_prints_hint(self):
        self.set_launchctl_mode("hang")
        proc = self.run_try(timeout=0.25)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertIn(TIMEOUT_HINT, combined)
        state = self.read_ctl_state()
        self.assertTrue(any(ev[0] == "bootout" for ev in state["events"]))
        self.assertEqual(state["loaded"], {})
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertIs(rec["timed_out"], True)
        self.assertIs(rec["unloaded"], True)

    def test_try_sigint_unloads(self):
        self.set_launchctl_mode("sigint")
        proc = self.run_try(timeout=5)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        state = self.read_ctl_state()
        self.assertTrue(any(ev[0] == "bootout" for ev in state["events"]))
        self.assertEqual(state["loaded"], {})
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertIs(rec["unloaded"], True)

    def test_try_bootstrap_fail_leaves_nothing(self):
        self.set_launchctl_mode("bootstrap_fail")
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        state = self.read_ctl_state()
        self.assertEqual(state["loaded"], {})
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)

    def test_try_other_process_deny_ignored(self):
        self.set_log_cfg("ok", [
            "2026-12-26 17:10:01.000 Df kernel[0:1] (Sandbox) System Policy: Spotlight(444) deny(1) file-read-data /foo",
            "2026-12-26 17:10:02.000 Df kernel[0:1] (Sandbox) System Policy: curl(555) deny(1) file-read-data /bar",
        ])
        proc = self.run_try()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["system_denied"], [])

    def test_try_log_command_failure_fails_closed(self):
        self.set_log_cfg("fail", [])
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)

    def test_try_unload_fail_names_label_and_bootout_cmd(self):
        self.set_launchctl_mode("bootout_fail")
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        state = self.read_ctl_state()
        tmp_label = state["captured_plists"][0]["Label"]
        expected_cmd = "launchctl bootout gui/{}/{}".format(os.getuid(), tmp_label)
        self.assertIn(tmp_label, combined)
        self.assertIn(expected_cmd, combined)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertIs(rec["unloaded"], False)

    def test_try_program_override_and_check_matching_sha(self):
        alt_prog = self.make_prog(
            self.root / "alt" / "prog_alt.py",
            "print('alt-program-ran')\n",
        )
        proc = self.run_try(program=alt_prog)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = self.read_ctl_state()
        self.assertEqual(state["captured_plists"][0]["ProgramArguments"][3], str(alt_prog))
        rec = self.read_receipt()
        self.assertIs(rec["ok"], True)
        self.assertEqual(rec["program_sha256"], sha256_file(alt_prog))
        self.assertTrue(rec.get("program_override"))

        chk_fail = self.run_check()
        self.assertEqual(self.stop_code(chk_fail), "PROGRAM_CHANGED")

        shutil.copyfile(alt_prog, self.prog)
        self.prog.chmod(0o755)
        chk_ok = self.run_check()
        self.assertEqual(chk_ok.returncode, 0, chk_ok.stdout + chk_ok.stderr)
        self.assertTrue(chk_ok.stdout.strip().startswith("GATE_OK"), chk_ok.stdout)

    def test_check_seven_distinct_stop_codes(self):
        no_rec = self.run_check()
        self.assertEqual(self.stop_code(no_rec), "NO_RECEIPT")

        proc = self.run_try()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        orig_plist = self.plist.read_bytes()
        orig_prog = self.prog.read_bytes()
        receipt_path = self.single_receipt_path()
        orig_receipt = receipt_path.read_bytes()
        codes = []

        # 1. Change one arg in ProgramArguments
        self.write_plist(self.plist, prog_args=[str(self.interp), "-I", "-B", str(self.prog), "--extra-flag"])
        codes.append(self.stop_code(self.run_check()))
        self.plist.write_bytes(orig_plist)

        # 2. Change one byte in program file
        self.prog.write_bytes(orig_prog + b"#x\n")
        codes.append(self.stop_code(self.run_check()))
        self.prog.write_bytes(orig_prog)

        # 3. Swap interpreter
        interp_b = self.make_interp(self.root / "bin_b" / "python3", "interp-b-different")
        self.write_plist(self.plist, prog_args=[str(interp_b), "-I", "-B", str(self.prog)])
        codes.append(self.stop_code(self.run_check()))
        self.plist.write_bytes(orig_plist)

        # 4. Expired receipt
        expired = json.loads(orig_receipt.decode("utf-8"))
        expired["timestamp"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        receipt_path.write_text(json.dumps(expired), encoding="utf-8")
        codes.append(self.stop_code(self.run_check(max_age_days=7)))

        # 5. ok is string "true" instead of JSON boolean true
        str_ok = json.loads(orig_receipt.decode("utf-8"))
        str_ok["ok"] = "true"
        receipt_path.write_text(json.dumps(str_ok), encoding="utf-8")
        codes.append(self.stop_code(self.run_check()))

        # 6. Receipt is not JSON
        receipt_path.write_text("{not valid json", encoding="utf-8")
        codes.append(self.stop_code(self.run_check()))

        # 7. Receipt is a symlink
        backup = self.root / "valid_backup.json"
        backup.write_bytes(orig_receipt)
        receipt_path.unlink()
        receipt_path.symlink_to(backup)
        codes.append(self.stop_code(self.run_check()))

        self.assertEqual(
            codes,
            [
                "ARGS_CHANGED",
                "PROGRAM_CHANGED",
                "INTERPRETER_CHANGED",
                "RECEIPT_EXPIRED",
                "RECEIPT_NOT_OK",
                "RECEIPT_CORRUPT",
                "RECEIPT_IS_SYMLINK",
            ],
        )
        self.assertEqual(len(set(codes)), 7)

        # Additional checks: env change and workdir change
        receipt_path.unlink()
        receipt_path.write_bytes(orig_receipt)
        self.write_plist(
            self.plist,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TZ": "UTC"},
        )
        self.assertEqual(self.stop_code(self.run_check()), "ENV_CHANGED")
        self.plist.write_bytes(orig_plist)
        other_dir = self.root / "other_work"
        other_dir.mkdir()
        self.write_plist(self.plist, workdir=str(other_dir))
        self.assertEqual(self.stop_code(self.run_check()), "WORKDIR_CHANGED")

    def test_redaction_env_values_and_tokens_never_leak(self):
        secret_env_val = "s3cr3t-" + "env-" + "value-" + "998877"
        custom_env_val = "custom-" + "canary-" + "value-" + "445566"
        gh_tok = "ghp_" + "AbCdEf1234" * 3
        tg_tok = "123456789" + ":" + "AA" + "BbCcDdEeFf11223344556677889900"
        bearer_tok = "eyJhbGciOi" + "Jub25lIn0." + "eyJzdWIiOiIxIn0." + "sig123456"
        plain_line = "hello normal output line"

        self.write_plist(
            self.plist,
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "TZ": "Asia/Taipei",
                "MY_SECRET_KEY": secret_env_val,
                "CUSTOM_CANARY": custom_env_val,
            },
        )
        self.make_prog(
            self.prog,
            "\n".join([
                "print({!r})".format(plain_line),
                "print({!r})".format("Authorization: Bearer " + bearer_tok),
                "print({!r})".format("token=" + "abc123def456"),
                "print({!r})".format("git=" + gh_tok),
                "print({!r})".format("bot" + tg_tok),
                "print({!r})".format("leaked " + custom_env_val),
                "",
            ]),
        )
        proc = self.run_try()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        raw_receipt = self.single_receipt_path().read_text(encoding="utf-8")
        combined_output = proc.stdout + proc.stderr
        for sensitive in (secret_env_val, custom_env_val, gh_tok, tg_tok, bearer_tok, "abc123def456"):
            self.assertNotIn(sensitive, raw_receipt)
            self.assertNotIn(sensitive, combined_output)

        rec = json.loads(raw_receipt)
        self.assertEqual(rec["env_names"], ["CUSTOM_CANARY", "MY_SECRET_KEY", "PATH", "TZ"])
        self.assertIn(plain_line, rec["output_tail"])
        self.assertEqual(rec["output_tail"].count("（略）"), 5)

    def test_try_bash_entry_catches_python_deny_ignores_safari(self):
        fake_bash = write_executable(
            self.root / "bin_sh" / "bash",
            "#!/bin/sh\nexec /bin/sh \"$@\"\n",
        )
        run_sh = self.make_prog(self.root / "app" / "run.sh", "#!/bin/sh\necho ok\n")
        self.write_plist(self.plist, prog_args=[str(fake_bash), str(run_sh)])

        self.set_log_cfg("ok", [
            "2026-12-26 17:10:01.000 Df kernel[0:1] (Sandbox) System Policy: Python(123) deny(1) file-read-data /disk",
        ])
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("Python(123) deny(1)", proc.stdout)
        self.assertEqual(self.stop_code(self.run_check()), "RECEIPT_DENIED")

        shutil.rmtree(self.receipts / self.label)
        self.set_log_cfg("ok", [
            "2026-12-26 17:10:02.000 Df kernel[0:1] (Sandbox) System Policy: Safari(9) deny(1) file-read-data /disk",
        ])
        proc_ok = self.run_try()
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
        chk_ok = self.run_check()
        self.assertEqual(chk_ok.returncode, 0, chk_ok.stdout + chk_ok.stderr)
        self.assertTrue(chk_ok.stdout.strip().startswith("GATE_OK"), chk_ok.stdout)

    def test_try_interrupt_during_bootstrap_unloads(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name):
                if self.ctl_state.exists():
                    self.ctl_state.unlink()
                label_dir = self.receipts / self.label
                if label_dir.exists():
                    shutil.rmtree(label_dir)
                ready = self.root / ("ready-" + sig.name)
                if ready.exists():
                    ready.unlink()
                self.set_launchctl_mode("bootstrap_hang", ready_path=str(ready))
                proc = subprocess.Popen(
                    [
                        sys.executable, "-I", "-B", str(SCRIPT),
                        "try",
                        "--plist", str(self.plist),
                        "--receipts", str(self.receipts),
                        "--timeout", "10",
                        "--launchctl", str(self.launchctl),
                        "--log-bin", str(self.log_bin),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(ready.exists(), "bootstrap did not reach ready state")
                proc.send_signal(sig)
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 2, out + err)
                state = self.read_ctl_state()
                self.assertTrue(any(ev[0] == "bootout" for ev in state["events"]))
                self.assertEqual(state["loaded"], {})
                rec = self.read_receipt()
                self.assertIs(rec["ok"], False)
                self.assertIs(rec["interrupted"], True)
                self.assertIs(rec["unloaded"], True)

    def test_json_secrets_and_home_masking(self):
        fake_home = self.root / "fakehome"
        home_work = fake_home / "work"
        home_work.mkdir(parents=True)
        home_prog = self.make_prog(
            fake_home / "app" / "job.py",
            "\n".join([
                "print('{\"token\": \"json-tok-value-112233\"}')",
                "print(\"{'api_key': 'json-key-value-445566'}\")",
                "print({!r})".format("path " + str(fake_home / "notes" / "a.txt")),
                "print('safe PATH=/usr/bin:/bin TZ=Asia/Taipei PIN=abc')",
                "",
            ]),
        )
        self.write_plist(
            self.plist,
            prog_args=[str(self.interp), "-I", "-B", str(home_prog)],
            env={
                "HOME": str(fake_home),
                "PATH": "/usr/bin:/bin",
                "TZ": "Asia/Taipei",
                "PIN": "abc",
            },
            workdir=str(home_work),
        )
        self.set_log_cfg("ok", [
            "2026-12-26 17:10:01.000 Df kernel[0:1] (Sandbox) System Policy: Python(42) deny(1) file-read-data {}".format(
                fake_home / "secret-dir"
            ),
        ])
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        raw_receipt = self.single_receipt_path().read_text(encoding="utf-8")
        combined = proc.stdout + proc.stderr
        for leaked in ("json-tok-value-112233", "json-key-value-445566", str(fake_home)):
            self.assertNotIn(leaked, raw_receipt)
            self.assertNotIn(leaked, combined)
        rec = json.loads(raw_receipt)
        self.assertEqual(rec["working_directory"], "~/work")
        self.assertEqual(rec["program_arguments"][3], "~/app/job.py")
        self.assertIn("path ~/notes/a.txt", rec["output_tail"])
        self.assertIn("safe PATH=/usr/bin:/bin TZ=Asia/Taipei PIN=abc", rec["output_tail"])
        self.assertEqual(rec["output_tail"].count("（略）"), 2)
        self.assertIn("~/secret-dir", rec["system_denied"][0])
        self.assertIn("~/secret-dir", proc.stdout)

        # Clean run with same HOME paths must pass check
        shutil.rmtree(self.receipts / self.label)
        self.set_log_cfg("ok", [])
        self.assertEqual(self.run_try().returncode, 0)
        chk = self.run_check()
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertTrue(chk.stdout.strip().startswith("GATE_OK"), chk.stdout)

    def test_try_query_failure_treated_as_not_unloaded(self):
        self.set_launchctl_mode("print_error")
        proc = self.run_try()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertIn("launchctl bootout", combined)
        self.assertIn("未確認卸載", combined)
        rec = self.read_receipt()
        self.assertIs(rec["ok"], False)
        self.assertIs(rec["unloaded"], False)

        shutil.rmtree(self.receipts / self.label)
        missing_ctl = self.root / "no-such-launchctl"
        proc2 = self.run_gate(
            "try",
            "--plist", str(self.plist),
            "--receipts", str(self.receipts),
            "--launchctl", str(missing_ctl),
            "--log-bin", str(self.log_bin),
        )
        self.assertEqual(proc2.returncode, 2, proc2.stdout + proc2.stderr)
        combined2 = proc2.stdout + proc2.stderr
        self.assertIn("launchctl bootout", combined2)
        self.assertIn("未確認卸載", combined2)
        self.assertIs(self.read_receipt()["unloaded"], False)

    def test_bad_plist_program_key_and_relative_paths(self):
        # Program key present
        doc = {
            "Label": self.label,
            "Program": str(self.prog),
            "ProgramArguments": [str(self.interp), "-I", "-B", str(self.prog)],
            "WorkingDirectory": str(self.workdir),
        }
        self.plist.write_bytes(plistlib.dumps(doc))
        for p in (self.run_try(), self.run_check()):
            self.assertEqual(self.stop_code(p), "BAD_PLIST")
            self.assertIn("ProgramArguments", p.stdout)

        # Relative interpreter path
        self.write_plist(self.plist, prog_args=["python3", "-I", "-B", str(self.prog)])
        for p in (self.run_try(), self.run_check()):
            self.assertEqual(self.stop_code(p), "BAD_PLIST")
            self.assertIn("絕對路徑", p.stdout)

        # Relative program path
        self.write_plist(self.plist, prog_args=[str(self.interp), "-I", "-B", "prog.py"])
        for p in (self.run_try(), self.run_check()):
            self.assertEqual(self.stop_code(p), "BAD_PLIST")
            self.assertIn("絕對路徑", p.stdout)

    def test_try_fail_prints_all_reasons_and_next_steps(self):
        cases = [
            ("bootstrap_fail", "ok", [], "print('ok')", 10, "排程未載入"),
            ("hang", "ok", [], "print('ok')", 0.2, "執行逾時"),
            ("normal", "ok", [], "import sys\nsys.exit(3)\n", 10, "程式結束碼為 3"),
            (
                "normal",
                "ok",
                ["2026-12-26 17:10:01.000 Df kernel[0:1] (Sandbox) System Policy: Python(4321) deny(1) file-read-data /disk"],
                "print('ok')",
                10,
                "系統隱私權限擋下 1 筆存取",
            ),
            ("normal", "fail", [], "print('ok')", 10, "系統紀錄查詢失敗"),
            ("bootout_fail", "ok", [], "print('ok')", 10, "暫時排程未確認卸載"),
        ]
        for ctl_mode, log_mode, log_lines, body, timeout, expected in cases:
            with self.subTest(expected=expected):
                label_dir = self.receipts / self.label
                if label_dir.exists():
                    shutil.rmtree(label_dir)
                self.set_launchctl_mode(ctl_mode)
                self.set_log_cfg(log_mode, log_lines)
                self.make_prog(self.prog, body)
                proc = self.run_try(timeout=timeout)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("原因：", proc.stdout)
                self.assertIn(expected, proc.stdout)

    def test_fake_log_rejects_bad_start_and_predicate(self):
        valid_pred = 'process == "kernel" AND eventMessage CONTAINS "System Policy:" AND eventMessage CONTAINS "deny("'
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        bad_cases = [
            ("future", "2099-01-01 00:00:00", valid_pred),
            ("stale", "2020-01-01 00:00:00", valid_pred),
            ("bad_pred", now_str, "FALSEPREDICATE"),
        ]
        for name, start_val, pred_val in bad_cases:
            with self.subTest(case=name):
                res = subprocess.run(
                    [str(self.log_bin), "show", "--start", start_val, "--predicate", pred_val],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 64, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
