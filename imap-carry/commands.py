"""Print commands from verified real receipts; never execute them."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
from common import REVIEWED_NEW_QUARTER

HERE = Path(__file__).resolve().parent
OLD = '07ae0af658019b68c1a71082d4f614be99e1356bc520128795545ace2e00d5d1'
NEW = '51b3d69ea3cf3517dde73c3c26a002d0d7cd2419f59831da8f05b3aadea486f2'
COMPATIBLE_BACKUP_CONTROL = '1c7f2e2da5c1d6cfa3a78886cedc965e54e5cb7fa6a41569e994d2efd0e7348a'
COMPATIBLE_ASSEMBLY_CONTROL = '86af7439154e00a3337901acd8397a8aa6f44f0ec4e7554f25290057ae91ad81'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def receipt(directory, action, *, allow_review=False):
    transport = json.loads((directory / 'transport.json').read_bytes())
    for filename, key in [('stdout.txt', 'stdoutSha256'), ('stderr.txt', 'stderrSha256')]:
        if sha((directory / filename).read_bytes()) != transport[key]:
            raise RuntimeError('transport_receipt_drift')
    if (transport['action'] != action or transport['sshExitCode'] not in ({0, 2} if allow_review else {0})
            or transport['status'] != 'REMOTE_RESULT_RECORDED'):
        raise RuntimeError('receipt_not_successful_action')
    return transport, json.loads((directory / 'stdout.txt').read_bytes())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--backup-receipt-directory', type=Path, required=True)
    parser.add_argument('--assembly-receipt-directory', type=Path)
    parser.add_argument('--control-manifest', type=Path, required=True)
    parser.add_argument('--expected-control-sha', required=True)
    parser.add_argument('--approve-new-quarter-rows', action='store_true')
    args = parser.parse_args()
    if args.approve_new_quarter_rows and not args.assembly_receipt_directory:
        raise RuntimeError('reviewed_assembly_receipt_required')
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
        assembly_transport, assembly = receipt(args.assembly_receipt_directory, 'assemble', allow_review=args.approve_new_quarter_rows)
        if args.approve_new_quarter_rows:
            if (assembly_transport['sshExitCode'] != 2
                    or assembly_transport['controlManifestSha256'] != COMPATIBLE_ASSEMBLY_CONTROL
                    or assembly['status'] != 'ASSEMBLY_REVIEW_REQUIRED'
                    or assembly.get('reasonCode') != 'stock_changed_requires_assistant_review'
                    or assembly.get('exitCode') != 0
                    or {key: assembly.get(key) for key in REVIEWED_NEW_QUARTER} != REVIEWED_NEW_QUARTER):
                raise RuntimeError('reviewed_assembly_identity')
        allowed_controls = {args.expected_control_sha, COMPATIBLE_ASSEMBLY_CONTROL} if args.approve_new_quarter_rows else {args.expected_control_sha}
        allowed_status = 'ASSEMBLY_REVIEW_REQUIRED' if args.approve_new_quarter_rows else 'ASSEMBLED_PASS_NOT_INSTALLED'
        if (assembly_transport['restorePoint'] != point or assembly_transport['controlManifestSha256'] not in allowed_controls
                or assembly['status'] != allowed_status
                or not re.fullmatch('[a-f0-9]{64}', assembly['policySha256'])
                or not re.fullmatch('[a-f0-9]{12}', assembly['assemblyId'])):
            raise RuntimeError('assembly_not_installable')
        commands['install'] = shlex.join(['python3', '-B', str(HERE / 'outer-operate.py'), 'install', *common,
                                          '--assembly-id', assembly['assemblyId'], '--approved-policy-sha', assembly['policySha256'],
                                          *(['--approve-new-quarter-rows'] if args.approve_new_quarter_rows else [])])
    print(json.dumps({'status': 'COMMANDS_PREPARED_NOT_EXECUTED', 'point': point,
                      'backupTransportSha256': sha((args.backup_receipt_directory / 'transport.json').read_bytes()),
                      'backupControlManifestSha256': transport['controlManifestSha256'],
                      'controlManifestSha256': args.expected_control_sha, 'commands': commands,
                      'instruction': '每步逐條執行、核讀回才往下；不要批次執行。install 只在人工核對組裝摘要後使用。'},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
