#!/usr/bin/env python3
"""Verify the exact JC-106 tar before trying the temporary socket destination."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from operate import JC106_MANIFEST, JC106_MONITOR, JC106_TAR, sha

HERE = Path(__file__).resolve().parent
MAC_CANDIDATE = Path('/Volumes/JCV-Projects/jcv-code-dev/local/share/jcv-monitor-candidates-20261122/round-5')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', type=Path, default=MAC_CANDIDATE,
                        help='directory containing the pinned JC-106 program.tar')
    args = parser.parse_args()
    library = HERE.parent / 'package.py'
    package = {'__name__': 'ops38_offline_package'}
    exec(compile(library.read_bytes(), str(library), 'exec'), package)
    package.update(TAR_SHA=JC106_TAR, MANIFEST_SHA=JC106_MANIFEST)
    files = package['verify_archive']((args.candidate_dir / 'program.tar').read_bytes())
    if sha(files['scripts/imap/production-monitor.mjs']) != JC106_MONITOR:
        raise RuntimeError('candidate_monitor_entry_drift')
    print(f"Verified JC-106 archive {JC106_TAR} and {len(files) - 1} content files", flush=True)
    with tempfile.TemporaryDirectory(prefix='ops38-verified-program-') as temporary:
        program = Path(temporary)
        for name, data in files.items():
            path = program / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        subprocess.run(['node', '--test', str(HERE / 'offline.test.mjs')], check=True,
                       env={**os.environ, 'OPS38_VERIFIED_PROGRAM': str(program),
                            'OPS38_VERIFIED_ENTRY_SHA': JC106_MONITOR})


if __name__ == '__main__':
    main()
