"""Compatibility backup entry using the same frozen transport and receipts."""
import importlib.util
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location('ops11_ledger_transport', Path(__file__).with_name('outer-operate.py'))
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)

if __name__ == '__main__':
    raise SystemExit(transport.main(['backup', *sys.argv[1:]]))
