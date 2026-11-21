#!/usr/bin/env python3
"""Verify the exact OPS-17 tar before trying the temporary socket destination."""
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ARCHIVE = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/final-3b0a86d/monitor/program.tar')


def main():
    library = HERE.parent / 'package.py'
    package = {'__name__': 'ops38_offline_package'}
    exec(compile(library.read_bytes(), str(library), 'exec'), package)
    files = package['verify_archive'](ARCHIVE.read_bytes())
    print(f"Verified OPS-17 archive {package['TAR_SHA']} and {len(files) - 1} content files", flush=True)
    with tempfile.TemporaryDirectory(prefix='ops38-verified-program-') as temporary:
        program = Path(temporary)
        for name, data in files.items():
            path = program / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        subprocess.run(['node', str(HERE / 'offline.test.mjs'), str(program)], check=True)


if __name__ == '__main__':
    main()
