#!/usr/bin/python3
"""Unprivileged sudo adapter for preinstalled Playwright OS dependencies."""
import json, pathlib, shlex, subprocess, sys
args = sys.argv[1:]
if len(args) != 4 or args[:3] != ['--', 'sh', '-c']:
    sys.exit('CI has no sudo privilege; only verified preinstalled Playwright dependencies are supported')
parts = args[3].split('&&')
if len(parts) != 2 or parts[0].strip() != 'apt-get update':
    sys.exit('unsupported privileged operation')
words = shlex.split(parts[1])
if words[:4] != ['apt-get', 'install', '-y', '--no-install-recommends']:
    sys.exit('unsupported package operation')
packages = words[4:]
approved = set(json.loads(pathlib.Path('/opt/jcv-ci/packages.json').read_text()))
if not packages or not set(packages) <= approved:
    sys.exit('OS dependency package is outside bootstrap manifest')
for p in packages:
    r = subprocess.run(['/usr/bin/dpkg-query', '-W', '-f=${Status}', p], capture_output=True, text=True)
    if r.returncode or r.stdout != 'install ok installed':
        sys.exit('OS dependency missing: ' + p)
print('CI: all requested Playwright OS dependency packages are installed and verified; no root job privileges')
