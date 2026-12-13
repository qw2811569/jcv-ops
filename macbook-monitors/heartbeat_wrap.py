#!/usr/bin/env python3
"""Forward the original monitor output and report its return code to mac-mini."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_common import interval, record


def run(command, timeout=300):
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        return 127, b"", f"monitor: {type(exc).__name__}\n".encode()
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired as exc:
        # A shell can leave children holding the pipes open.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.stdout.close()
        proc.stderr.close()
        proc.wait(timeout=5)
        return 124, exc.stdout or b"", exc.stderr or b""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", choices=["main-ci-red"], required=True)
    parser.add_argument("--interval", type=interval, default=900)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("missing monitor command")
    rc, out, err = run(command)
    for stream, raw in ((sys.stdout, out), (sys.stderr, err)):
        stream.buffer.write(raw)
        stream.buffer.flush()
    streams = (err, out) if rc else (out, err)
    summary = next((line.strip() for raw in streams for line in reversed(raw.decode("utf-8", "replace").splitlines())
                    if line.strip()), f"rc={rc}")
    _, errors = record(args.name, "fail" if rc else "ok", summary, args.interval)
    if errors:
        print("monitor:", ", ".join(errors), "failed", file=sys.stderr)
    return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    raise SystemExit(main())
