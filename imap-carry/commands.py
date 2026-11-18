"""Print commands from verified real receipts; never execute them."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex

HERE = Path(__file__).resolve().parent
OLD = '07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1'
NEW = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
COMPATIBLE_BACKUP_CONTROL = '1c7f2e2da5c1d6cfa3a78886cedc965e54e5cb7fa6a41569e994d2efd0e7348a'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def receipt(directory, action):
    transport = json.loads((directory / 'transport.json').read_bytes())
    for filename, key in [('stdout.txt', 'stdoutSha256'), ('stderr.txt', 'stderrSha256')]:
        if sha((directory / filename).read_bytes()) != transport[key]:
            raise RuntimeError('transport_receipt_drift')
    if transport['action'] != action or transport['sshExitCode'] != 0 or transport['status'] != 'REMOTE_RESULT_RECORDED':
        raise RuntimeError('receipt_not_successful_action')
    return transport, json.loads((directory / 'stdout.txt').read_bytes())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--backup-receipt-directory', type=Path, required=True)
    parser.add_argument('--assembly-receipt-directory', type=Path)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    args = parser.parse_args()
    control = args.control_manifest.read_bytes()
    if sha(control) != args.expected_control_sha:
        raise RuntimeError('control_manifest_sha')
    for row in json.loads(control)['files']:
        if not re.fullmatch('[a-z-]+[.]py', row['path']) or sha((HERE / row['path']).read_bytes()) != row['sha256']:
            raise RuntimeError('control_source_drift')
    transport, backup = receipt(args.backup_receipt_directory, 'backup')
    point = backup['point']
    if (backup['status'] != 'RESTORE_POINT_SAVED_RUNTIME_UNCHANGED' or backup['baseline'] != OLD
            or backup['candidate'] != NEW or backup['runtimeChanged'] is not False or not backup['policyAbsent']
            or not re.fullmatch('/opt/jcv-imap/backups/ops23-20261118T[0-9]{6}[+]0800-[a-f0-9]{8}', point)
            or transport['controlManifestSha256'] not in {args.expected_control_sha, COMPATIBLE_BACKUP_CONTROL}):
        raise RuntimeError('backup_identity_or_control_sha')
    commands = {}
    common = ['--restore-point', point, '--control-manifest', str(args.control_manifest.resolve()),
              '--expected-control-sha', args.expected_control_sha]
    for action in ['stage', 'activate', 'assemble', 'verify', 'rollback-check', 'rollback', 'readback']:
        commands[action] = shlex.join(['python3', '-B', str(HERE / 'outer-operate.py'), action, *common])
    commands['readbackFull'] = shlex.join(['python3', '-B', str(HERE / 'outer-operate.py'), 'readback', *common,
                                         '--readback-phase', 'full'])
    if args.assembly_receipt_directory:
        assembly_transport, assembly = receipt(args.assembly_receipt_directory, 'assemble')
        if (assembly_transport['restorePoint'] != point or assembly_transport['controlManifestSha256'] != args.expected_control_sha
                or assembly['status'] != 'ASSEMBLED_PASS_NOT_INSTALLED'
                or not re.fullmatch('[a-f0-9]{64}', assembly['policySha256'])
                or not re.fullmatch('[a-f0-9]{12}', assembly['assemblyId'])):
            raise RuntimeError('assembly_not_installable')
        commands['install'] = shlex.join(['python3', '-B', str(HERE / 'outer-operate.py'), 'install', *common,
                                          '--assembly-id', assembly['assemblyId'], '--approved-policy-sha', assembly['policySha256']])
    print(json.dumps({'status': 'COMMANDS_PREPARED_NOT_EXECUTED', 'point': point,
                      'backupTransportSha256': sha((args.backup_receipt_directory / 'transport.json').read_bytes()),
                      'backupControlManifestSha256': transport['controlManifestSha256'],
                      'controlManifestSha256': args.expected_control_sha, 'commands': commands,
                      'instruction': '每步逐條執行、核讀回才往下；不要批次執行。install 只在人工核對組裝摘要後使用。'},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
