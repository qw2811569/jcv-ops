#!/usr/bin/env python3
"""Offline unit tests for scripts/check.py partitioning and cd-puller sharding."""
from __future__ import annotations

import fnmatch
import importlib.util
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
CHECK_PY = ROOT / 'scripts' / 'check.py'
CD_PULLER_TEST_PY = ROOT / 'macmini' / 'cd-puller' / 'test_cd_puller.py'
TEST_FILE_PATTERNS = ('test_*.py', '*.test.py', '*.test.mjs', '*.test.js', '*.test.sh')


def _is_test_file(rel_path: str) -> bool:
    name = PurePosixPath(rel_path).name
    return any(fnmatch.fnmatch(name, pattern) for pattern in TEST_FILE_PATTERNS)


def validate_test_inventory(tracked_files, registered, excluded, *, existing_files=None) -> list[str]:
    """Return error messages for unrun test files or stale/duplicate exclusions."""
    tracked_set = set(tracked_files)
    registered_set = set(registered)
    excluded_set = set(excluded)
    errors: list[str] = []

    for path in sorted(tracked_set):
        if _is_test_file(path) and path not in registered_set and path not in excluded_set:
            errors.append(f'這支測試沒有人跑，請加進 scripts/check.py：{path}')

    for path in sorted(excluded_set):
        if path in registered_set:
            errors.append(f'EXCLUDED_TESTS 重複列出了已執行測試：{path}')
        exists = path in tracked_set if existing_files is None else path in existing_files
        if not exists or path not in tracked_set:
            errors.append(f'EXCLUDED_TESTS 裡的檔案已不存在：{path}')

    return errors


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _command_identity(cmd):
    return (cmd.name, cmd.kind, cmd.argv, cmd.cwd, cmd.isolated_jobs_env)


def _flatten_suite(suite):
    cases = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_flatten_suite(item))
        else:
            cases.append(item)
    return cases


def _case_key(case):
    return f'{type(case).__qualname__}.{case._testMethodName}'


class CheckPartsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.check = _load_module('jcv_ops_check_under_test', CHECK_PY)
        cls.cd_test = _load_module('jcv_ops_cd_puller_test_under_test', CD_PULLER_TEST_PY)

    def test_parse_part_spec_valid_and_invalid(self) -> None:
        self.assertEqual(self.check.parse_part_spec('1/1'), (1, 1))
        self.assertEqual(self.check.parse_part_spec('1/4'), (1, 4))
        self.assertEqual(self.check.parse_part_spec('6/6'), (6, 6))
        self.assertEqual(self.check.parse_part_spec('3/8'), (3, 8))

        invalid_specs = [
            '',
            '0/4',
            '5/4',
            '1/0',
            '-1/4',
            '1/-4',
            '1/2/3',
            'a/4',
            '1/b',
            ' 1/4',
            '1/4 ',
            '1 / 4',
            '01/4',
        ]
        for raw in invalid_specs:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    self.check.parse_part_spec(raw)

    def test_partition_commands_exact_coverage_n_1_to_8(self) -> None:
        base = self.check.build_commands()
        base_ids = [_command_identity(cmd) for cmd in base]
        self.assertEqual(len(base_ids), len(set(base_ids)), 'base commands must be unique')

        for part_count in range(1, 9):
            with self.subTest(n=part_count):
                buckets = self.check.partition_commands(base, part_count)
                self.assertEqual(len(buckets), part_count)
                collected = [_command_identity(cmd) for bucket in buckets for cmd in bucket]
                self.assertEqual(len(collected), len(base_ids))
                self.assertEqual(sorted(collected), sorted(base_ids))

    def test_plan_commands_exact_coverage_and_sharding_n_1_to_8(self) -> None:
        base = self.check.build_commands()
        cd_name = self.check.CD_PULLER_NAME
        non_cd_base = [_command_identity(cmd) for cmd in base if cmd.name != cd_name]

        unpartitioned = self.check.plan_commands(None)
        self.assertEqual(unpartitioned, base)
        cd_entries = [cmd for cmd in unpartitioned if cmd.name == cd_name]
        self.assertEqual(len(cd_entries), 1)
        self.assertEqual(cd_entries[0].env_overrides, ())

        part_one_of_one = self.check.plan_commands((1, 1))
        self.assertEqual(part_one_of_one, base)

        for part_count in range(1, 9):
            with self.subTest(n=part_count):
                expected_k = 1 if part_count == 1 else min(self.check.CD_PULLER_SHARDS, part_count)
                all_planned = []
                for part_index in range(1, part_count + 1):
                    all_planned.extend(self.check.plan_commands((part_index, part_count)))

                non_cd_planned = [
                    _command_identity(cmd)
                    for cmd in all_planned
                    if not cmd.name.startswith(cd_name)
                ]
                self.assertEqual(len(non_cd_planned), len(non_cd_base))
                self.assertEqual(sorted(non_cd_planned), sorted(non_cd_base))

                cd_planned = [cmd for cmd in all_planned if cmd.name.startswith(cd_name)]
                self.assertEqual(len(cd_planned), expected_k)
                if expected_k == 1:
                    self.assertEqual(cd_planned[0].name, cd_name)
                    self.assertEqual(cd_planned[0].env_overrides, ())
                else:
                    expected_shards = {f'{s}/{expected_k}' for s in range(1, expected_k + 1)}
                    seen_shards = []
                    for cmd in cd_planned:
                        env_map = dict(cmd.env_overrides)
                        self.assertIn('CD_PULLER_SHARD', env_map)
                        seen_shards.append(env_map['CD_PULLER_SHARD'])
                    self.assertEqual(len(seen_shards), expected_k)
                    self.assertEqual(set(seen_shards), expected_shards)

    def test_plan_commands_balance_sanity_for_n_6(self) -> None:
        buckets = [self.check.plan_commands((i, 6)) for i in range(1, 7)]
        macos_buckets = [
            idx for idx, b in enumerate(buckets)
            if any(cmd.name == 'imap-backup/test_macos.py' for cmd in b)
        ]
        self.assertEqual(len(macos_buckets), 1)
        macos_bucket = buckets[macos_buckets[0]]
        heavy_companions = [
            cmd.name for cmd in macos_bucket
            if cmd.name == 'macmini/prod-watch/test_prod_watch.py'
            or cmd.name.startswith(self.check.CD_PULLER_NAME)
        ]
        self.assertEqual(heavy_companions, [], f'test_macos.py should be isolated, got {heavy_companions}')

        shard_counts = [
            sum(1 for cmd in b if cmd.name.startswith(self.check.CD_PULLER_NAME))
            for b in buckets
        ]
        self.assertEqual(sum(shard_counts), self.check.CD_PULLER_SHARDS)
        self.assertLess(max(shard_counts), self.check.CD_PULLER_SHARDS)

    def test_unlisted_new_test_file_assigned_without_table_change(self) -> None:
        base = list(self.check.build_commands())
        synthetic_name = 'new-area/test_brand_new.py'
        self.assertNotIn(synthetic_name, self.check.ESTIMATED_SECONDS)
        synthetic = self.check.CheckCommand(
            name=synthetic_name,
            argv=(sys.executable, '-B', str(ROOT / synthetic_name)),
        )
        extended = base + [synthetic]
        for part_count in range(1, 9):
            with self.subTest(n=part_count):
                buckets = self.check.partition_commands(extended, part_count)
                matches = [cmd.name for bucket in buckets for cmd in bucket if cmd.name == synthetic_name]
                self.assertEqual(matches, [synthetic_name])

    def test_cli_list_commands_and_invalid_parts(self) -> None:
        self.assertTrue(
            hasattr(self.check, 'plan_commands'),
            'scripts/check.py must implement --list-commands and --part before invoking CLI',
        )
        full_proc = subprocess.run(
            [sys.executable, '-B', str(CHECK_PY), '--list-commands'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(full_proc.returncode, 0, full_proc.stderr)
        full_lines = [line for line in full_proc.stdout.splitlines() if line]
        expected_base = [cmd.name for cmd in self.check.build_commands()]
        self.assertEqual(full_lines, expected_base)

        listed_parts = []
        for part_index in range(1, 7):
            proc = subprocess.run(
                [sys.executable, '-B', str(CHECK_PY), '--part', f'{part_index}/6', '--list-commands'],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = [line for line in proc.stdout.splitlines() if line]
            self.assertTrue(lines)
            listed_parts.extend(lines)

        expected_part_lines = []
        for part_index in range(1, 7):
            for cmd in self.check.plan_commands((part_index, 6)):
                prefix = ' '.join(f'{k}={v}' for k, v in cmd.env_overrides)
                expected_part_lines.append(f'{prefix} {cmd.name}' if prefix else cmd.name)
        self.assertEqual(len(listed_parts), len(set(listed_parts)))
        self.assertEqual(sorted(listed_parts), sorted(expected_part_lines))

        for bad in ('0/4', '5/4', 'bad'):
            with self.subTest(bad=bad):
                proc = subprocess.run(
                    [sys.executable, '-B', str(CHECK_PY), '--part', bad, '--list-commands'],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertNotEqual(proc.returncode, 0)

    def test_cd_puller_parse_shard_spec(self) -> None:
        self.assertEqual(self.cd_test.parse_shard_spec('1/1'), (1, 1))
        self.assertEqual(self.cd_test.parse_shard_spec('1/4'), (1, 4))
        self.assertEqual(self.cd_test.parse_shard_spec('4/4'), (4, 4))
        for bad in ('0/4', '5/4', '1/0', 'bad', ' 1/4', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.cd_test.parse_shard_spec(bad)

    def test_cd_puller_discover_and_shard_coverage_n_1_to_8(self) -> None:
        loaded_full = unittest.TestLoader().loadTestsFromModule(self.cd_test)
        expected_ids = sorted(_case_key(c) for c in _flatten_suite(loaded_full))
        self.assertGreater(len(expected_ids), 0)

        all_ids = self.cd_test.discover_test_ids(self.cd_test)
        self.assertEqual(all_ids, expected_ids)
        self.assertTrue(all(tid.startswith('CdPullerUnitTests.test_') for tid in all_ids))

        for shard_count in range(1, 9):
            with self.subTest(n=shard_count):
                selected_all = []
                loaded_all = []
                for shard_index in range(1, shard_count + 1):
                    shard = self.cd_test.select_shard_tests(all_ids, shard_index, shard_count)
                    selected_all.extend(shard)
                    loader = self.cd_test._ShardedTestLoader(shard_index, shard_count)
                    suite = loader.loadTestsFromModule(self.cd_test)
                    loaded_keys = [_case_key(c) for c in _flatten_suite(suite)]
                    self.assertEqual(loaded_keys, shard)
                    loaded_all.extend(loaded_keys)
                self.assertEqual(len(selected_all), len(all_ids))
                self.assertEqual(set(selected_all), set(all_ids))
                self.assertEqual(len(loaded_all), len(all_ids))
                self.assertEqual(set(loaded_all), set(all_ids))

    def test_cd_puller_empty_shard_does_not_fallback_to_all(self) -> None:
        all_ids = self.cd_test.discover_test_ids(self.cd_test)
        overflow_index = len(all_ids) + 1
        overflow_count = len(all_ids) + 2
        loader = self.cd_test._ShardedTestLoader(overflow_index, overflow_count)
        suite = loader.loadTestsFromModule(self.cd_test)
        self.assertEqual(_flatten_suite(suite), [])

    def test_cd_puller_direct_execution_without_env_is_unsharded(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != self.cd_test.SHARD_ENV_VAR}
        proc = subprocess.run(
            [sys.executable, '-B', str(CD_PULLER_TEST_PY), '--help'],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn('[cd-puller shard', proc.stdout)

    def test_all_tracked_test_files_are_registered_or_excluded(self) -> None:
        proc = subprocess.run(
            ['git', '-c', f'safe.directory={ROOT}', 'ls-files'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        tracked_files = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        registered = {cmd.name for cmd in self.check.build_commands()}
        excluded = self.check.EXCLUDED_TESTS
        self.assertEqual(len(excluded), len(set(excluded)), 'EXCLUDED_TESTS must not contain duplicates')
        existing_files = {p for p in excluded if (ROOT / p).is_file()}
        errors = validate_test_inventory(
            tracked_files,
            registered,
            excluded,
            existing_files=existing_files,
        )
        self.assertEqual(errors, [], '\n'.join(errors))

    def test_validate_test_inventory_catches_unrun_and_stale_entries(self) -> None:
        tracked = ['a/test_ok.py', 'foo/test_orphan.py', 'old/test_skip.py']
        registered = {'a/test_ok.py'}
        excluded = ('old/test_skip.py', 'gone/test_missing.py')
        existing = {'old/test_skip.py'}
        errors = validate_test_inventory(tracked, registered, excluded, existing_files=existing)
        self.assertIn('這支測試沒有人跑，請加進 scripts/check.py：foo/test_orphan.py', errors)
        self.assertTrue(any('gone/test_missing.py' in err for err in errors), errors)

        dup_errors = validate_test_inventory(['a/test_ok.py'], {'a/test_ok.py'}, ('a/test_ok.py',), existing_files={'a/test_ok.py'})
        self.assertTrue(any('a/test_ok.py' in err for err in dup_errors), dup_errors)

    def test_unpartitioned_run_strips_inherited_cd_puller_shard(self) -> None:
        base_env = {'PATH': '/usr/bin', 'CD_PULLER_SHARD': '1/4', 'KEEP_ME': 'yes'}
        cleaned = self.check.build_run_env(base_env)
        self.assertNotIn('CD_PULLER_SHARD', cleaned)
        self.assertEqual(cleaned['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertEqual(cleaned['KEEP_ME'], 'yes')

        overridden = self.check.build_run_env(base_env, (('CD_PULLER_SHARD', '2/4'),))
        self.assertEqual(overridden['CD_PULLER_SHARD'], '2/4')

        with patch.dict(os.environ, {'CD_PULLER_SHARD': '1/4'}, clear=False), \
                patch.object(self.check.subprocess, 'run') as mock_run:
            self.check.run([sys.executable, '-B', 'dummy.py'])
        passed_env = mock_run.call_args.kwargs['env']
        self.assertNotIn('CD_PULLER_SHARD', passed_env)
        self.assertEqual(passed_env['PYTHONDONTWRITEBYTECODE'], '1')


if __name__ == '__main__':
    unittest.main()
