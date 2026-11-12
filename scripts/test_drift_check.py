#!/usr/bin/env python3
"""所有檔案與清單都在 tempfile；不讀取現役設定。"""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('drift-check.py')


class DriftCheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='jcv-ops-drift-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.installed = self.root / 'installed'
        self.installed.mkdir()
        self.manifest = self.root / 'source-files.tsv'

    def fixture(self, repo=b'baseline', installed=b'baseline', name='tool.py'):
        if repo is not None:
            (self.repo / name).write_bytes(repo)
        if installed is not None:
            (self.installed / name).write_bytes(installed)
        with self.manifest.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream, delimiter='\t')
            writer.writerow(['repo_path', 'installed_source', 'sha256'])
            writer.writerow([name, self.installed / name,
                             hashlib.sha256(b'baseline').hexdigest()])

    def run_check(self, *args):
        return subprocess.run([sys.executable, '-B', str(SCRIPT),
                               '--manifest', str(self.manifest),
                               '--repo-root', str(self.repo), *args],
                              capture_output=True, text=True, cwd=self.root,
                              timeout=10)

    def assert_status(self, status, code):
        result = self.run_check('--json')
        self.assertEqual(result.returncode, code, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['files'][0]['status'], status)
        self.assertEqual(data['summary'][status], 1)
        self.assertEqual(data['exit_code'], code)
        human = self.run_check()
        self.assertEqual(human.returncode, code)
        self.assertIn(status, human.stdout)
        self.assertNotIn('baseline', human.stdout)

    def test_一致_exit_0(self):
        self.fixture()
        self.assert_status('一致', 0)

    def test_repo已改_exit_1(self):
        self.fixture(repo=b'repo changed')
        self.assert_status('repo 已改', 1)

    def test_現役已改_exit_1(self):
        self.fixture(installed=b'installed changed')
        self.assert_status('現役已改', 1)

    def test_兩邊都改_exit_1(self):
        self.fixture(repo=b'same new version', installed=b'same new version')
        self.assert_status('兩邊都改', 1)

    def test_現役檔不見_exit_1(self):
        self.fixture(installed=None)
        self.assert_status('現役檔不見', 1)

    def test_repo檔不見_exit_1(self):
        self.fixture(repo=None)
        self.assert_status('repo 檔不見', 1)

    def test_兩邊都不見_保留兩側狀態(self):
        self.fixture(repo=None, installed=None)
        self.assert_status('repo 檔不見', 1)
        data = json.loads(self.run_check('--json').stdout)
        self.assertEqual(data['files'][0]['installed_error'], '檔案不見')

    def test_表格讀不到_exit_2(self):
        for args in [(), ('--json',)]:
            result = self.run_check(*args)
            self.assertEqual(result.returncode, 2)
            self.assertIn('表格讀不到', result.stdout + result.stderr)
        self.assertEqual(json.loads(self.run_check('--json').stdout),
                         {'error': '表格讀不到或格式錯誤'})

    def test_表格格式錯誤_exit_2(self):
        for content in ['wrong header\n',
                        'repo_path\tinstalled_source\tsha256\nx\ty\tbad\n',
                        'repo_path\tinstalled_source\tsha256\nx\n']:
            self.manifest.write_text(content, encoding='utf-8')
            self.assertEqual(self.run_check().returncode, 2)

    def test_不展開萬用字元或家目錄(self):
        self.fixture(name='~*.py')
        self.assert_status('一致', 0)

    def test_跟隨symlink(self):
        self.fixture()
        path = self.installed / 'tool.py'
        target = self.root / 'target'
        path.rename(target)
        path.symlink_to(target)
        self.assert_status('一致', 0)
        target.unlink()
        self.assert_status('現役檔不見', 1)

    def test_非一般檔案不讀取(self):
        self.fixture(installed=None)
        (self.installed / 'tool.py').mkdir()
        self.assert_status('讀取失敗', 1)

    def test_混合列只要一列走樣就失敗(self):
        self.fixture()
        with self.manifest.open('a', encoding='utf-8') as stream:
            stream.write('missing.py\t' + str(self.installed / 'missing.py')
                         + '\t' + '0' * 64 + '\n')
        result = self.run_check('--json')
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(data['summary']['一致'], 1)
        self.assertEqual(data['summary']['repo 檔不見'], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
