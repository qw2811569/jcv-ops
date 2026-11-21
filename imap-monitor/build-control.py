#!/usr/bin/env python3
"""Local-only source fingerprint, consumed by the fixed Assistant transport."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAMES = ['outer-deploy.py', 'control.py', 'package.py', 'inspect.py']
UNITS = ['jcv-imap-reader.service', 'jcv-imap-monitor.service', 'jcv-imap-monitor.timer',
         'jcv-imap-monitor-heartbeat.service', 'jcv-imap-monitor-heartbeat.timer']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--inspect', action='store_true')
    parser.add_argument('--stop-history', action='store_true')
    args = parser.parse_args()
    if args.stop_history and not args.inspect:
        parser.error('--stop-history requires --inspect')
    files = ([ROOT / 'inspect.py', ROOT / 'outer-operate.py'] if args.inspect else
             [ROOT / name for name in NAMES] + [ROOT / 'assets' / name for name in UNITS])
    if args.stop_history:
        files.append(ROOT / 'stop-history.py')
    rows = []
    for path in sorted(files):
        if path.is_symlink():
            raise RuntimeError('control_symlink')
        rows.append({'path': path.relative_to(ROOT.parent).as_posix(),
                     'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    raw = (json.dumps({'files': rows}, sort_keys=True, indent=2) + '\n').encode()
    target = ROOT.parent / ('.tmp/ops38-inspect-manifest.json' if args.stop_history else
                            '.tmp/ops17-control-manifest.json' if args.inspect else
                            '.tmp/ops17-deploy-control-manifest.json')
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(raw)
    print(hashlib.sha256(raw).hexdigest())


if __name__ == '__main__':
    main()
