"""Prepare commands and an immutable local handoff from verified native receipts.

The Assistant runs --publish-handoff after deployment; never dispatches SSH.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops25_transport', HERE / 'outer-operate.py')
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
HANDOFF = Path('/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops25-handoff')
MAINLINE = Path('/home/chenkuichen/app/jcv-ops')
OLD = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
NEW = 'c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f'
POLICY_SHA = 'fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64'


def require(value, code):
    if not value:
        raise RuntimeError(code)


def receipt(directory, action, pin):
    row = json.loads((directory / 'transport.json').read_bytes())
    for name, key in [('stdout.txt', 'stdoutSha256'), ('stderr.txt', 'stderrSha256')]:
        require(transport.sha((directory / name).read_bytes()) == row[key], 'receipt_bytes_drift')
    value = json.loads((directory / 'stdout.txt').read_bytes())
    require(row['status'] == 'REMOTE_RESULT_RECORDED' and row['sshExitCode'] == 0
            and row['action'] == action and row['controlManifestSha256'] == pin, 'receipt_action_or_control')
    return row, value


def commands(point, manifest, pin, source=HERE.parent):
    common = ['--restore-point', point, '--control-manifest', str(manifest), '--expected-control-sha', pin]
    result = {action: shlex.join(['python3', '-B', str(source / 'imap-carry/outer-operate.py'), action, *common])
              for action in ['stage', 'activate', 'verify', 'rollback-check', 'rollback', 'readback', 'ledger-readback']}
    result['readbackFull'] = result['readback'] + ' --readback-phase full'
    return result


def publish(args, backup, control):
    require(not HANDOFF.exists() and not HANDOFF.is_symlink(), 'handoff_already_exists')
    values = {}
    directories = {'backup': args.backup_receipt_directory}
    for entry in args.receipt:
        name, path = entry.split('=', 1)
        require(name in {'stage', 'activate', 'verify', 'rollback-check', 'readback', 'readbackFull', 'ledger-readback'}
                and name not in directories, 'handoff_receipt_name')
        directory = Path(path)
        row, value = receipt(directory, 'readback' if name == 'readbackFull' else name, args.expected_control_sha)
        require(row['restorePoint'] == backup['point'], 'handoff_foreign_point')
        if name == 'readbackFull':
            require(row.get('readbackPhase') == 'full', 'handoff_full_phase')
        directories[name], values[name] = directory, value
    require({'stage', 'activate', 'verify', 'rollback-check'} <= set(values), 'handoff_deployment_receipts_required')
    require(values['stage']['status'] == 'STAGED_PINNED_NOT_ACTIVATED'
            and values['stage']['candidate'] == NEW
            and values['activate']['status'] == 'ACTIVATED_POLICY_PRESERVED'
            and values['activate']['candidate'] == NEW
            and values['verify']['status'] == 'DEPLOYMENT_VERIFIED_PUBLICATION_NOT_INFERRED'
            and values['verify']['candidate'] == NEW and values['verify']['policySha256'] == POLICY_SHA
            and values['rollback-check']['status'] == 'ROLLBACK_READY_NOT_EXECUTED'
            and values['rollback-check']['target'] == OLD
            and values['rollback-check']['preservePolicySha256'] == POLICY_SHA
            and values['rollback-check']['removePolicySha256'] is None, 'handoff_native_deployment_not_verified')
    HANDOFF.mkdir(mode=0o700)
    manifest = HANDOFF / args.control_manifest.name
    manifest.write_bytes(control)
    (HANDOFF / 'restore-point.json').write_text(json.dumps(backup, ensure_ascii=False, indent=2))
    for name, directory in directories.items():
        target = HANDOFF / 'receipts' / name
        target.mkdir(parents=True, mode=0o700)
        for path in directory.iterdir():
            require(path.is_file() and not path.is_symlink(), 'handoff_receipt_type')
            shutil.copyfile(path, target / path.name)
    fixed = commands(backup['point'], manifest, args.expected_control_sha, MAINLINE)
    (HANDOFF / 'commands.json').write_text(json.dumps(fixed, ensure_ascii=False, indent=2))
    for name in ['readback', 'readbackFull', 'ledger-readback', 'rollback-check', 'rollback']:
        (HANDOFF / (name + '.sh')).write_text('#!/bin/sh\nset -eu\nexec ' + fixed[name] + '\n')
    verifier = '''import hashlib,json
from pathlib import Path
root=Path('/home/chenkuichen/app/jcv-ops')
here=Path(__file__).resolve().parent
pin=PIN
path=here/MANIFEST
raw=path.read_bytes()
assert hashlib.sha256(raw).hexdigest()==pin, 'control_manifest_sha'
value=json.loads(raw)
assert value['schema']=='imap.ops25-control/v1', 'control_schema'
for row in value['files']:
 p=root/'imap-carry'/row['path']
 assert not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==row['sha256'], 'source_drift:'+row['path']
print('CONTROL_SOURCES_SHA_PASS')
'''.replace('PIN', repr(args.expected_control_sha)).replace('MANIFEST', repr(manifest.name))
    (HANDOFF / 'verify-mainline.py').write_text(verifier)
    (HANDOFF / 'README.md').write_text(
        '# OPS-25 持久交接\n\n新包與回退已核驗；地圖與帳本是否恢復請讀自然排程收據，不以部署代替。\n\n'
        '合併並更新主線後，先跑 `python3 -B ' + str(HANDOFF / 'verify-mainline.py') + '`。\n'
        '各 `.sh` 以 `sh` 執行；命令指向 jcv-ops 主線，來源或 SHA 漂移即停。\n'
        'rollback 只回現用前版並保留既有政策，不自動執行，不刪任何歷史。\n'
        'readbackFull 固定選部署後第一個平日 18:30；重跑不改選較新的成功場次。\n'
        'ledger-readback 讀部署後第一份日報；舊 pending 保存的 repositoryRoot 不會被換包修正。\n')
    hashes = {path.relative_to(HANDOFF).as_posix(): transport.sha(path.read_bytes())
              for path in HANDOFF.rglob('*') if path.is_file()}
    (HANDOFF / 'handoff-manifest.json').write_text(json.dumps({'point': backup['point'], 'files': hashes}, indent=2))
    for path in HANDOFF.rglob('*'):
        if path.is_file():
            path.chmod(0o400)
    for path in sorted(HANDOFF.rglob('*'), key=lambda path: len(path.parts), reverse=True):
        if path.is_dir():
            path.chmod(0o500)
    HANDOFF.chmod(0o500)
    print(json.dumps({'status': 'PERSISTENT_HANDOFF_SAVED_READ_ONLY', 'path': str(HANDOFF),
                      'point': backup['point'], 'files': len(hashes) + 1}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--backup-receipt-directory', type=Path, required=True)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--publish-handoff', action='store_true')
    parser.add_argument('--receipt', action='append', default=[])
    args = parser.parse_args()
    source = transport.sources(args.control_manifest, args.expected_control_sha)
    require('jc84.py' in source, 'ops25_control_required')
    row, backup = receipt(args.backup_receipt_directory, 'backup', args.expected_control_sha)
    require(backup['schema'] == 'imap.ops25-backup/v1'
            and backup['status'] == 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED'
            and backup['baseline'] == OLD and backup['candidate'] == NEW and backup['runtimeChanged'] is False
            and backup['policyAbsent'] is False and backup['policyBefore']['sha256'] == POLICY_SHA
            and re.fullmatch('/opt/jcv-imap/backups/ops25-[0-9]{8}T[0-9]{6}[+]0800-[a-f0-9]{8}', backup['point']),
            'backup_identity')
    if args.publish_handoff:
        publish(args, backup, args.control_manifest.read_bytes())
    else:
        print(json.dumps({'status': 'COMMANDS_PREPARED_NOT_EXECUTED', 'point': backup['point'],
                          'commands': commands(backup['point'], args.control_manifest.resolve(), args.expected_control_sha),
                          'instruction': '逐條執行並核收據；不手動執行 publisher、daily 或 capture。'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
