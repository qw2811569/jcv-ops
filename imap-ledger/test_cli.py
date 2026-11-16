"""Development-only integration: actual merged unit command through current."""
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile
import unittest
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


PRE_ENTRY_FIX_SOURCE = '4c98f3a2defe9b652a281ae5484b23968e1825fa'


def approved_qa_root(path, expected_source):
    if (not isinstance(expected_source, str) or not re.fullmatch('[a-f0-9]{40}', expected_source)
            or expected_source == '0' * 40):
        raise ValueError('approved_source_commit_required')
    if expected_source in {PRE_ENTRY_FIX_SOURCE, '43303490175a6f33727d6f8b886aea42bc1aef63'}:
        raise ValueError('await_jc58_source')
    root = Path(path).resolve(strict=True)
    manifest = json.loads((root / 'bundle-manifest.json').read_bytes())
    source = manifest.get('runtimeSourceCommit', manifest.get('sourceCommit'))
    if source != expected_source:
        raise ValueError('qa_source_commit_mismatch')
    rows = {row['path']: row for row in manifest['files']}
    required = ['ledger/daily.mjs', 'pipeline/run-live.mjs', 'pipeline/market-lineage.mjs']
    for relative in required:
        name = 'lecture/新手投資講座/industry-map/' + relative
        if name not in rows:
            raise ValueError('qa_required_module_missing')
        candidate = root / name
        if not candidate.resolve().is_relative_to(root) or candidate.is_symlink():
            raise ValueError('qa_module_path_invalid')
        raw = candidate.read_bytes()
        if hashlib.sha256(raw).hexdigest() != rows[name]['sha256'] or len(raw) != rows[name]['bytes']:
            raise ValueError('qa_module_hash_mismatch')
    return root


def unit_settings():
    settings = {}
    for name in ['ledger.service', 'ledger-hardening.conf']:
        for line in (HERE / 'assets' / name).read_text().splitlines():
            if '=' in line and not line.startswith('#'):
                key, value = line.split('=', 1)
                settings[key] = value
    return settings


class UnitConfigurationBoundary(unittest.TestCase):
    def test_daily_unit_keeps_relative_entry_and_finite_timeout(self):
        settings = unit_settings()
        self.assertEqual(settings['WorkingDirectory'], '/opt/jcv-imap/current')
        self.assertEqual(settings['TimeoutStartSec'], '30min')
        self.assertEqual(settings['User'], 'jcv-imap')
        self.assertEqual(settings['Group'], 'jcv-imap')
        self.assertEqual(settings['PrivateNetwork'], 'yes')
        shell = shlex.split(settings['ExecStart'])
        self.assertEqual(shell[:2], ['/bin/sh', '-c'])
        arguments = shlex.split(shell[2])
        self.assertEqual(arguments[:3], ['exec', 'node', 'lecture/新手投資講座/industry-map/ledger/daily.mjs'])
        self.assertEqual(arguments[3:], ['--close-previous-day', '--root', '$IMAP_DATA_ROOT',
                                        '--ledger-root', '$IMAP_LEDGER_ROOT'])


class CandidateBindingBoundary(unittest.TestCase):
    def test_old_or_missing_source_cannot_reuse_old_qa(self):
        for source in [None, '', '0' * 40, PRE_ENTRY_FIX_SOURCE, '43303490175a6f33727d6f8b886aea42bc1aef63']:
            with self.subTest(source=source), self.assertRaises(ValueError):
                approved_qa_root(HERE, source)

    def test_different_runtime_source_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp') as temporary:
            root = Path(temporary)
            (root / 'bundle-manifest.json').write_text(json.dumps({'sourceCommit': 'a' * 40, 'files': []}))
            with self.assertRaisesRegex(ValueError, 'qa_source_commit_mismatch'):
                approved_qa_root(root, 'b' * 40)

    def test_missing_runtime_module_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp') as temporary:
            root = Path(temporary)
            (root / 'bundle-manifest.json').write_text(json.dumps({'sourceCommit': 'b' * 40, 'files': []}))
            with self.assertRaisesRegex(ValueError, 'qa_required_module_missing'):
                approved_qa_root(root, 'b' * 40)


class UnitCliBoundary(unittest.TestCase):
    def test_current_symlink_unit_command_writes_real_previous_day_report(self):
        if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
            raise RuntimeError('development host required')
        qa = approved_qa_root(os.environ['OPS11_QA_ROOT'], os.environ.get('OPS11_SOURCE_COMMIT'))
        settings = unit_settings()
        command = settings['ExecStart']
        self.assertEqual(settings['WorkingDirectory'], '/opt/jcv-imap/current')
        self.assertEqual(settings['TimeoutStartSec'], '30min')
        with tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp') as temporary:
            home = Path(temporary)
            current = home / 'current'
            current.symlink_to(qa, target_is_directory=True)
            data = home / 'data'
            environment = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8',
                           'IMAP_REPO_ROOT': str(current), 'IMAP_DATA_ROOT': str(data),
                           'IMAP_LEDGER_ROOT': str(data / 'prediction-ledger'),
                           'IMAP_FINMIND_ENV_FILE': str(home / 'no-credential.env')}
            result = subprocess.run(shlex.split(command), cwd=current, env=environment,
                                    capture_output=True, timeout=30, umask=int(settings['UMask'], 8))
            self.assertEqual(result.returncode, 0, result.stderr.decode()[-1000:])
            report = json.loads(result.stdout)
            self.assertEqual(report['schema'], 'imap.daily-blindspot/v1')
            self.assertEqual(report['reportStatus'], 'interrupted')
            generated = datetime.fromisoformat(report['generatedAt'].replace('Z', '+00:00'))
            expected_date = (generated.astimezone(ZoneInfo('Asia/Taipei')).date() - timedelta(days=1)).isoformat()
            self.assertEqual(report['asOfDate'], expected_date)
            self.assertEqual(report['externalCalls'], {'ai': 0, 'finmind': 0, 'other': 0})
            paths = list((data / 'prediction-ledger/daily').glob('*.json'))
            self.assertEqual(len(paths), 1)
            raw = paths[0].read_bytes()
            self.assertEqual(paths[0].stem, hashlib.sha256(raw).hexdigest())
            persisted = json.loads(raw)
            self.assertEqual(persisted, {key: value for key, value in report.items() if key != 'sha256'})
            if 'sha256' in report:
                self.assertEqual(report['sha256'], paths[0].stem)
            self.assertEqual(stat.S_IMODE(paths[0].stat().st_mode), 0o600)


    def test_jc58_current_absolute_entry_also_writes_report(self):
        if os.uname().nodename.split('.')[0] != 'jcv-code-dev':
            raise RuntimeError('development host required')
        qa = approved_qa_root(os.environ['OPS11_QA_ROOT'], os.environ.get('OPS11_SOURCE_COMMIT'))
        with tempfile.TemporaryDirectory(dir=HERE.parent / '.tmp') as temporary:
            home = Path(temporary)
            current = home / 'current'
            current.symlink_to(qa, target_is_directory=True)
            data = home / 'data'
            environment = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8',
                           'IMAP_FINMIND_ENV_FILE': str(home / 'no-credential.env')}
            entry = current / 'lecture/新手投資講座/industry-map/ledger/daily.mjs'
            result = subprocess.run(['node', str(entry), '--root', str(data), '--ledger-root',
                                     str(data / 'prediction-ledger'), '--close-previous-day'],
                                    cwd=current, env=environment, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr.decode()[-1000:])
            report = json.loads(result.stdout)
            self.assertEqual(report['schema'], 'imap.daily-blindspot/v1')
            self.assertEqual(report['externalCalls'], {'ai': 0, 'finmind': 0, 'other': 0})
            self.assertEqual(len(list((data / 'prediction-ledger/daily').glob('*.json'))), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
