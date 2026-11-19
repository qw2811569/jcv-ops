"""Create a source manifest locally; never dispatch or install anything."""
import importlib.util
import argparse
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops23_transport', HERE / 'outer-operate.py')
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', choices=['ops23', 'jc84'], default='ops23')
    args = parser.parse_args()
    task = 'ops25' if args.profile == 'jc84' else 'ops23'
    names = transport.JC84_SOURCES if args.profile == 'jc84' else transport.SOURCES
    raw = (json.dumps({'schema': 'imap.' + task + '-control/v1', 'files': [
        {'path': name, 'sha256': transport.sha((HERE / name).read_bytes())}
        for name in sorted(names)]}, indent=2) + '\n').encode()
    digest = transport.sha(raw)
    parent = HERE.parent / '.tmp'
    parent.mkdir(mode=0o700, exist_ok=True)
    path = parent / (task + '-control-' + digest + '.json')
    if path.exists():
        if path.read_bytes() != raw or path.is_symlink():
            raise RuntimeError('existing_manifest_mismatch')
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
    print(json.dumps({'status': 'SEALED_NOT_DISPATCHED', 'path': str(path), 'sha256': digest}))


if __name__ == '__main__':
    main()
