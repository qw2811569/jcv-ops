"""OPS-23 fixed facts and non-secret read-only primitives."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path('/opt/jcv-imap')
DATA = Path('/var/lib/jcv-imap')
SITE = Path('/srv/jcv-imap/site')
OLD = '07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1'
OLD_MANIFEST = 'd95c8432cb0380ad955f0ae3b3753a7d94099db25cb9dda4adb1ee05821f0917'
NEW = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
MANIFEST = '9c11f4812ead35d90a5835af96ec9fb3a0c5cf2572fee087a5fcbd8bef708d8b'
SOURCE_COMMIT = '22c282119efe35981dafadc407ddc4b42430f659'
CALENDAR_SHA = '02d74876b8c3eb28fecb410b26e571c6707266e7e270ed11917323b5e6e76277'
DECIDED_AT = '2026-11-17T03:12:37+08:00'
BINDINGS = {'implementationSha256': 'c7c194e712be5064bf7dc94eb8babcce4165d7e92ee822fe0e60ed4af72beaae',
            'proposalSha256': 'bb2177828c688bb9cc9b2a941121201f92e60b1fe86f56c21b3753f921b0f165'}
REVIEWED_NEW_QUARTER = {'assemblyId': '5e7d7481df8d',
                       'policySha256': 'fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64',
                       'receiptSha256': 'fdef9f4ec705edf7eccf9c1e2ca1639c18a54ff5b30b4a021bb4809764149ade'}
DOMAIN = 'lecture/新手投資講座/industry-map/'
DEADLINE = None
TASK = 'ops23'
OLD_FILES, NEW_FILES = 1394, 1406
PRESERVED_POLICY_SHA = None
DEPLOYMENT_FROM, DEPLOYMENT_UNTIL = '2026-11-18T09:14', '2026-11-18T18:20'
POLICY = DATA / 'policies/filing-season-carry-forward.json'
SERVICES = ['jcv-imap.service', 'jcv-imap-watchdog.service', 'jcv-imap-rollback.service',
            'jcv-imap-ledger.service', 'jcv-imap-ledger-export.service']
TIMERS = ['jcv-imap.timer', 'jcv-imap-watchdog.timer', 'jcv-imap-ledger.timer',
          'jcv-imap-ledger-export.timer']
PROPS = ['LoadState', 'ActiveState', 'SubState', 'UnitFileState', 'MainPID', 'ControlPID',
         'InvocationID', 'Job', 'Restart', 'User', 'Group', 'WorkingDirectory', 'ExecStart',
         'EnvironmentFiles', 'NextElapseUSecRealtime', 'LastTriggerUSec',
         'FragmentPath', 'DropInPaths', 'Result', 'ExecMainStatus']


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def check_deadline():
    require(DEADLINE is None or time.monotonic() < DEADLINE, 'operation_deadline')


def invoke(argv, timeout=20, input=None):
    check_deadline()
    remaining = timeout if DEADLINE is None else min(timeout, DEADLINE - time.monotonic())
    return subprocess.run(argv, input=input, capture_output=True, text=True, timeout=max(0.01, remaining),
                          env={'PATH': '/opt/jcv-imap/runtime/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TZ': 'UTC'})


def command(argv, timeout=20):
    result = invoke(argv, timeout=timeout)
    require(result.returncode == 0, 'command_failed_' + Path(argv[0]).name.replace('-', '_'))
    return result.stdout


def read(path):
    """Refuse symlinks in every component, including runtime-owned parents."""
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'absolute_path_required')
    parent = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'not_regular')
        return stream.read()


def facts(path, content=False):
    path = Path(path)
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return {'exists': False}
    kind = ('symlink' if stat.S_ISLNK(meta.st_mode) else 'directory' if stat.S_ISDIR(meta.st_mode)
            else 'file' if stat.S_ISREG(meta.st_mode) else 'other')
    row = {'exists': True, 'type': kind, 'uid': meta.st_uid, 'gid': meta.st_gid,
           'mode': format(stat.S_IMODE(meta.st_mode), '04o'), 'bytes': meta.st_size}
    if kind == 'symlink':
        row['target'] = os.readlink(path)
    if kind == 'file' and content:
        row['sha256'] = sha(read(path))
    return row


def identity():
    require(os.geteuid() == 0, 'root_required')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    result = {}
    for suffix, expected in [('instance/name', 'jcv-dev'),
                             ('project/project-id', 'jcv-dev-joyce-20260605'),
                             ('instance/id', '6713727124463636319')]:
        req = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + suffix,
                                     headers={'Metadata-Flavor': 'Google'})
        with opener.open(req, timeout=5) as response:
            result[suffix] = response.read().decode()
        require(result[suffix] == expected, 'wrong_host')
    return result


def units():
    result = {}
    for unit in SERVICES + TIMERS:
        argv = ['systemctl', 'show', unit, '--no-pager']
        argv += ['--property=' + name for name in PROPS]
        raw = command(argv)
        row = dict(line.split('=', 1) for line in raw.splitlines() if '=' in line)
        require(row.get('LoadState') == 'loaded', 'unit_not_loaded_' + unit)
        result[unit] = row
    return result


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))
