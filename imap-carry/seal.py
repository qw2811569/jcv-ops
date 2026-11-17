"""Create a source manifest locally; never dispatch or install anything."""
import importlib.util
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops23_transport', HERE / 'outer-operate.py')
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)


def main():
    raw = (json.dumps({'schema': 'imap.ops23-control/v1', 'files': [
        {'path': name, 'sha256': transport.sha((HERE / name).read_bytes())}
        for name in sorted(transport.SOURCES)]}, indent=2) + '\n').encode()
    digest = transport.sha(raw)
    parent = HERE.parent / '.tmp'
    parent.mkdir(mode=0o700, exist_ok=True)
    path = parent / ('ops23-control-' + digest + '.json')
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
