"""Exercise VM creation without starting Lima or using a pilot kit."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class SetupVM(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        checkout = directory / 'repo with spaces'
        self.home = directory / 'home'
        self.work = directory / 'elsewhere'
        self.work.mkdir()
        self.script = checkout / 'macbook-ci/setup-vm.sh'
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(HERE / 'setup-vm.sh', self.script)
        self.template = checkout / 'macbook-pilot/lima.yml'
        self.template.parent.mkdir()
        self.received = self.home / 'created.yml'
        limactl = self.home / 'ci-mac/tool/bin/limactl'
        limactl.parent.mkdir(parents=True)
        limactl.write_text('''#!/bin/bash
set -eu
case "$1" in
  --version|list|validate|start|shell) exit 0 ;;
  create) cat "$4" > "$HOME/created.yml" ;;
  *) exit 64 ;;
esac
''', encoding='utf-8')
        limactl.chmod(0o700)

    def run_setup(self):
        return subprocess.run(
            ['/bin/bash', str(self.script)], cwd=self.work,
            env={'HOME': str(self.home), 'PATH': os.defpath},
            capture_output=True, text=True, timeout=10,
        )

    def test_create_uses_repo_template_from_unrelated_working_directory(self):
        source = (HERE.parent / 'macbook-pilot/lima.yml').read_bytes()
        # A fixture-only comment distinguishes this file from any pilot kit on the host.
        template = b'# checkout-local fixture\n' + source
        self.template.write_bytes(template)
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.received.read_bytes(), b'cpus: 8\nmemory: 8GiB\n' + template)

    def test_missing_repo_template_fails_before_create(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('找不到或無法讀取 repo 的 Lima 設定', result.stderr)
        self.assertIn('macbook-pilot/lima.yml', result.stderr)
        self.assertFalse(self.received.exists())


if __name__ == '__main__':
    unittest.main()
