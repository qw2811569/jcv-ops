"""Create the OPS-28 control manifest and preserve the verified handoff."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shlex

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ops28_transport', HERE / 'outer-operate-ops28.py')
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)
MAINLINE = Path('/home/chenkuichen/app/jcv-ops')
HANDOFF = t.CANDIDATES / 'ops28-handoff'
OLD = 'c6095094c303c293b3cbd0862ac691198bba1b1aa6b257c6a9dbcc85dbff801f'
POLICY = 'fdcff67986f2cb9cfe1f2d78e894b20421af586628cf7fc2f1be0fd47e662d64'
ACTIONS = ['inspect', 'backup', 'stage', 'activate', 'verify', 'rollback-check']
HANDOFF_ACTIONS = ['readback', 'readbackFull', 'ledger-readback', 'rollback-check', 'rollback']


def seal(output):
    rows = [{'path': name, 'sha256': t.sha((t.REPO / name).read_bytes())} for name in sorted(t.SOURCES)]
    t.record(output, {'schema': 'imap.ops28-control/v1', 'tarSha256': t.TAR_SHA, 'files': rows})
    pin = t.sha(output.read_bytes())
    t.sources(output, pin)
    print(json.dumps({'status': 'SEALED_NOT_DISPATCHED', 'path': str(output), 'sha256': pin}))


def commands(point, manifest, pin, checkout):
    prefix = ['python3', '-B', str(checkout / 'imap-carry/outer-operate-ops28.py')]
    common = ['--control-manifest', str(manifest), '--expected-control-sha', pin]
    result = {}
    for name in [*ACTIONS, *HANDOFF_ACTIONS]:
        action = 'readback' if name == 'readbackFull' else name
        argv = [*prefix, action, *common]
        if action not in {'inspect', 'backup'}:
            argv += ['--restore-point', point]
        if name == 'readbackFull':
            argv += ['--readback-phase', 'full']
        result[name] = shlex.join(argv)
    return result


def native_receipts(entries, source, pin):
    receipts, dirs = {}, {}
    for entry in entries:
        name, path = entry.split('=', 1)
        directory = Path(path)
        t.require(name in {*ACTIONS, *HANDOFF_ACTIONS} - {'rollback'} and name not in dirs
                  and directory.parent == t.RECEIPTS and directory.resolve(strict=True) == directory,
                  'handoff_receipt_location')
        action = 'readback' if name == 'readbackFull' else name
        phase = {'readback': 'first', 'readbackFull': 'full'}.get(name)
        receipts[name] = t.receipt(directory, source, pin, action, phase)
        dirs[name] = directory
    return receipts, dirs


def publish(manifest, pin, receipts, dirs):
    t.require(set(ACTIONS) <= receipts.keys(), 'handoff_deployment_receipts_required')
    backup = receipts['backup'][1]
    point = backup['point']
    t.require(re.fullmatch(t.POINT, point) and backup['schema'] == 'imap.ops28-backup/v1'
              and backup['baseline'] == OLD and backup['candidate'] == t.TAR_SHA
              and backup['policyBefore']['sha256'] == POLICY and backup['runtimeChanged'] is False,
              'backup_identity')
    for name, (row, _) in receipts.items():
        if name not in {'inspect', 'backup'}:
            t.require(row['restorePoint'] == point, 'handoff_foreign_point')
    stage, activate, verify, rollback = (receipts[name][1] for name in ['stage', 'activate', 'verify', 'rollback-check'])
    helper = '/opt/jcv-imap/bin/imap-admin'
    t.require(stage['candidate'] == activate['candidate'] == verify['candidate'] == t.TAR_SHA
              and stage['current'] == OLD and stage['rootGateAddedPaths'] == []
              and stage['controls'][helper] == backup['saved'][helper]['sha256']
              and activate['policySha256'] == verify['policySha256'] == rollback['preservePolicySha256'] == POLICY
              and activate['bindings'] == stage['bindings'] == verify['bindings']
              and rollback['removePolicySha256'] is None and rollback['point'] == point
              and rollback['target'] == rollback['previousTarSha256'] == OLD, 'handoff_deployment_identity')
    offline_path = dirs['inspect'] / 'offline-jc93.json'
    offline = json.loads(offline_path.read_bytes())
    t.require(offline['status'] == 'OFFLINE_JC93_PASS_NOT_DEPLOYED' and offline['controlManifestSha256'] == pin
              and offline['inspectStdoutSha256'] == receipts['inspect'][0]['stdoutSha256']
              and offline['tarSha256'] == t.TAR_SHA and offline['rollbackTarSha256'] == OLD
              and offline['p4RejectedOrPinned'] == 27 and offline['additionalExceptions'] == 0
              and offline['installedHelperRejections'] == 0, 'handoff_offline_identity')
    control = HANDOFF / 'control-manifest.json'
    fixed = commands(point, control, pin, MAINLINE)
    artifacts = {'control-manifest.json': manifest.read_bytes(), 'restore-point.json': (dirs['backup'] / 'stdout.txt').read_bytes(),
                 'commands.json': (json.dumps({a: fixed[a] for a in HANDOFF_ACTIONS}, indent=2) + '\n').encode()}
    for action in HANDOFF_ACTIONS:
        artifacts[action + '.sh'] = ('#!/bin/sh\nset -eu\nexec ' + fixed[action] + '\n').encode()
    for name, directory in dirs.items():
        names = ['transport.json', 'stdout.txt', 'stderr.txt', 'shared-check-stdout.txt', 'shared-check-stderr.txt']
        if name == 'inspect':
            names.append(offline_path.name)
        for file in names:
            path = directory / file
            t.require(path.is_file() and not path.is_symlink(), 'handoff_receipt_file')
            artifacts['receipts/' + name + '/' + file] = path.read_bytes()
    verify_line = 'python3 -B ' + str(MAINLINE / 'imap-carry/commands-jc93.py') + ' verify-mainline --control-manifest ' + str(control) + ' --expected-control-sha ' + pin
    artifacts['README.md'] = ('# OPS-28 持久交接\n\n合併並更新主線後，先核對操作工具。\n\n```sh\n' + verify_line +
                              '\n```\n\n用 `sh` 執行固定命令。`rollback` 需要外層依核准執行，會回 JC-84 並保留政策。\n'
                              '自然完整版與日報依原始收據判讀。後續讀回原件另存同一保全區的 `ops28-receipts/`。\n').encode()
    t.require(t.sha(artifacts['control-manifest.json']) == pin, 'handoff_control_drift')
    HANDOFF.mkdir(mode=0o700)
    for name, data in artifacts.items():
        path = HANDOFF / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        t.write(path, data)
    t.record(HANDOFF / 'handoff-manifest.json', {'point': point, 'files': {n: t.sha(v) for n, v in artifacts.items()}})
    for path in sorted(HANDOFF.rglob('*'), key=lambda item: len(item.parts), reverse=True):
        path.chmod(0o500 if path.is_dir() else 0o400)
    HANDOFF.chmod(0o500)
    print(json.dumps({'status': 'PERSISTENT_HANDOFF_SAVED_READ_ONLY', 'path': str(HANDOFF), 'point': point,
                      'files': len(artifacts) + 1}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['seal', 'prepare', 'publish-handoff', 'verify-mainline'])
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha')
    parser.add_argument('--receipt', action='append', default=[])
    args = parser.parse_args()
    if args.action == 'seal':
        return seal(args.control_manifest)
    pin = args.expected_control_sha
    source = t.sources(args.control_manifest, pin, MAINLINE if args.action == 'verify-mainline' else t.REPO)
    if args.action == 'verify-mainline':
        print('CONTROL_SOURCES_SHA_PASS')
        return
    receipts, dirs = native_receipts(args.receipt, source, pin)
    if args.action == 'publish-handoff':
        return publish(args.control_manifest, pin, receipts, dirs)
    point = receipts['backup'][1]['point']
    t.require(re.fullmatch(t.POINT, point), 'backup_identity')
    print(json.dumps({'status': 'COMMANDS_PREPARED_NOT_EXECUTED', 'point': point,
                      'commands': commands(point, args.control_manifest, pin, t.REPO)}, indent=2))


if __name__ == '__main__':
    main()
