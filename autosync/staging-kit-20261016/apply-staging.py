import os,json,pathlib,pwd,urllib.request
H=pathlib.Path('/home/chenkuichen')
def meta(k):
 q=urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/'+k,headers={'Metadata-Flavor':'Google'})
 return urllib.request.urlopen(q,timeout=5).read().decode()
identity={k:meta(v) for k,v in {'name':'instance/name','project':'project/project-id','instanceId':'instance/id'}.items()}
if identity != {'name': 'jcv-staging', 'project': 'jcv-code-dev-20261005', 'instanceId': '3948745368206475401'}:raise ValueError('native identity mismatch')
u=pwd.getpwnam('chenkuichen')
if os.getuid()==0:os.initgroups(u.pw_name,u.pw_gid);os.setgid(u.pw_gid);os.setuid(u.pw_uid)
if os.getuid()!=1001:raise ValueError('uid mismatch')
os.environ['HOME']=str(H)
os.chdir(H)
"""Only called by the existing operator after native identity and uid checks."""
import base64
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import uuid


def need(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe(path):
    need(path.is_absolute() and '..' not in path.parts, 'unsafe path')
    need(not any(p.is_symlink() for p in [path, *path.parents]), 'symlink refused')
    need(not path.exists() or path.is_file(), 'nonregular file refused')


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), 'atomic directory exchange failed')
    fd = os.open(a.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, raw, mode=0o644):
    tmp = path.with_name('.autosync-' + uuid.uuid4().hex)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(payload, root, allowed_external, fault=None):
    """Readers and swaps share the same hardlinked lock inode across generations."""
    need(root.is_dir() and not root.is_symlink(), 'invalid live profile')
    files = payload['files']
    need(len(files) == len({r['path'] for r in files}), 'duplicate destination')
    managed = {'state.json', 'AI_CONTEXT.md', 'shared-context.py'}
    decoded = []
    for row in files:
        p = Path(row['path'])
        safe(p)
        internal = p.is_relative_to(root)
        if internal:
            rel = p.relative_to(root)
            need(str(rel) in managed or (rel.parts[0] == 'evidence' and len(rel.parts) > 1), 'profile path not allowed')
        else:
            need(p.suffix == '.json' and any(p.is_relative_to(x) for x in allowed_external), 'external receipt not allowed')
        raw = base64.b64decode(row['data'], validate=True)
        need(sha(raw) == row['sha256'], 'payload checksum mismatch')
        decoded.append((p, raw, row, internal))
    need(managed <= {str(p.relative_to(root)) for p, _, _, internal in decoded if internal}, 'missing core profile')
    transaction = root.parent / ('jcv-development-autosync-generation-' + uuid.uuid4().hex)
    result = {'revision': payload['revision'], 'stateSha256': payload['stateSha256'], 'createdReceipts': [], 'files': len(files)}
    with (root / '.shared-context.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old_state = json.loads((root / 'state.json').read_bytes())
        old_sha = sha((root / 'state.json').read_bytes())
        need(old_state['revision'] <= payload['revision'], 'refuse revision downgrade')
        need(old_state['revision'] != payload['revision'] or old_sha == payload['stateSha256'], 'same revision different state')
        # Complete preflight before any new receipt is installed.
        for p, raw, row, internal in decoded:
            if internal and str(p.relative_to(root)) in managed:
                continue
            need(not p.exists() or sha(p.read_bytes()) == row['sha256'], 'RECEIPT_CONFLICT: ' + str(p))
        # Immutable additive dependencies are safe while the old generation stays live.
        for p, raw, row, internal in decoded:
            if internal and str(p.relative_to(root)) in managed:
                continue
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                safe(p)
                tmp = p.with_name('.autosync-receipt-' + uuid.uuid4().hex)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    with os.fdopen(fd, 'wb') as f:
                        f.write(raw)
                        f.flush()
                        os.fsync(f.fileno())
                    os.link(tmp, p)  # atomic exclusive publish, never partial receipt bytes
                    parent_fd = os.open(p.parent, os.O_DIRECTORY)
                    try:
                        os.fsync(parent_fd)
                    finally:
                        os.close(parent_fd)
                finally:
                    tmp.unlink(missing_ok=True)
                result['createdReceipts'].append(str(p))
            need(sha(p.read_bytes()) == row['sha256'], 'receipt readback mismatch')
        if fault == 'after-receipts':
            raise RuntimeError('injected failure before generation creation')
        # Hardlink existing files: preserve host-local originals without transferring secrets.
        shutil.copytree(root, transaction, symlinks=True, copy_function=os.link,
                        ignore=shutil.ignore_patterns('autosync', '__pycache__'))
        for p, raw, row, internal in decoded:
            if internal and str(p.relative_to(root)) in managed:
                atomic(transaction / p.relative_to(root), raw, row['mode'])
        for p, raw, row, internal in decoded:
            if internal:
                candidate = transaction / p.relative_to(root)
                need(candidate.is_file() and sha(candidate.read_bytes()) == row['sha256'], 'candidate file missing or changed')
        for directory, _, _ in os.walk(transaction, topdown=False):
            directory_fd = os.open(directory, os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        def check(where):
            cp = subprocess.run([sys.executable, '-B', str(where / 'shared-context.py'), '--root', str(where), 'check'],
                                capture_output=True, text=True, timeout=30, env={**os.environ, 'PYTHONDONTWRITEBYTECODE':'1'})
            need(cp.returncode == 0, 'candidate check failed')
            out = json.loads(cp.stdout)
            need(out['status'] == 'PASS' and out['revision'] == payload['revision'] and out['stateSha256'] == payload['stateSha256'], 'remote check mismatch')
            return out
        # Candidate check must not try to acquire the held, hardlinked lock.
        # Load and call checked() directly in a separate process instead.
        def unlocked_check(where):
            code = "import runpy,sys,json;from pathlib import Path;m=runpy.run_path(sys.argv[1]);s,r,t=m['checked'](Path(sys.argv[2]));print(json.dumps({'status':'PASS','revision':s['revision'],'stateSha256':m['digest'](r)}))"
            cp = subprocess.run([sys.executable, '-B', '-c', code, str(where/'shared-context.py'), str(where)], capture_output=True, text=True, timeout=30)
            need(cp.returncode == 0, 'candidate check failed')
            out = json.loads(cp.stdout)
            need(out['revision'] == payload['revision'] and out['stateSha256'] == payload['stateSha256'], 'remote check mismatch')
            return out
        unlocked_check(transaction)
        if fault == 'before-exchange':
            raise RuntimeError('injected failure before exchange')
        exchange(root, transaction)
        try:
            result['check'] = unlocked_check(root)
            for p, raw, row, internal in decoded:
                need(sha(p.read_bytes()) == row['sha256'], 'final file checksum mismatch')
            if fault == 'after-exchange':
                raise RuntimeError('injected failure after exchange')
        except BaseException:
            exchange(root, transaction)
            raise
        result['oldRevision'] = old_state['revision']
        result['backup'] = str(transaction)
    # Public CLI check after releasing the shared lock, with independent revision/SHA comparison.
    result['cliCheck'] = check(root)
    result['status'] = 'PASS'
    return result

payload=json.loads((Path(__file__).resolve().parent/"bundle.json").read_bytes())
result=apply(payload,Path('/home/chenkuichen/.config/jcv-development'),[Path(p) for p in ['/home/chenkuichen/app/test/.tmp/ci-vm-git-cache', '/home/chenkuichen/app/test/.tmp/runner21-stop']])
print(json.dumps(result))
