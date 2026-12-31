#!/usr/bin/env python3
"""Offline unit tests for scripts/check_gate.py and workflow wiring."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
GATE_PY = ROOT / 'scripts' / 'check_gate.py'
WORKFLOW_YML = ROOT / '.github' / 'workflows' / 'check.yml'
ACTION_YML = ROOT / '.github' / 'actions' / 'run-check-part' / 'action.yml'

EXPECTED_314 = [f'part-3-14-{i}' for i in range(1, 7)]
EXPECTED_39 = [f'part-3-9-{i}' for i in range(1, 7)]
EXPECTED_ALL = EXPECTED_314 + EXPECTED_39
EXPECTED_RUNS_ON = (
    "${{ vars.CI_HOSTED_AVAILABLE == 'true' && 'ubuntu-latest' "
    "|| fromJSON('[\"self-hosted\",\"jcv-mac-ci\"]') }}"
)


def _load_gate():
    spec = importlib.util.spec_from_file_location('jcv_ops_check_gate_under_test', str(GATE_PY))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules['jcv_ops_check_gate_under_test'] = module
    spec.loader.exec_module(module)
    return module


def _make_needs(expected, *, overrides=None, drop=()):
    data = {}
    durations = [120, 150, 180, 200, 220, 250]
    for idx, job_id in enumerate(expected):
        if job_id in drop:
            continue
        entry = {
            'result': 'success',
            'outputs': {'duration_sec': str(durations[idx % len(durations)])},
        }
        if overrides and job_id in overrides:
            entry.update(overrides[job_id])
        data[job_id] = entry
    return data


def _extract_job_blocks(workflow_text: str) -> dict[str, str]:
    lines = workflow_text.splitlines()
    jobs_start = None
    for idx, line in enumerate(lines):
        if line == 'jobs:':
            jobs_start = idx + 1
            break
    assert jobs_start is not None, 'missing jobs: section'
    blocks: dict[str, list[str]] = {}
    current = None
    for line in lines[jobs_start:]:
        match = re.match(r'^  ([A-Za-z0-9_-]+):\s*$', line)
        if match:
            current = match.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: '\n'.join(body) for name, body in blocks.items()}


def _extract_needs_list(block: str) -> list[str]:
    match = re.search(r'^    needs:\s*\[([^\]]+)\]\s*$', block, re.MULTILINE)
    if match:
        return [item.strip() for item in match.group(1).split(',') if item.strip()]
    return []


def _extract_expected_list(block: str) -> list[str]:
    unwrapped = re.sub(r'\\\s*\n\s*', ' ', block)
    match = re.search(r'--expected\s+([^\n]+)', unwrapped)
    if not match:
        return []
    return [token for token in match.group(1).split() if not token.startswith('--')]


class CheckGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate()

    def _run_cli(self, needs_raw: str, expected: list[str], *, label: str = 'check'):
        env = dict(os.environ)
        env['NEEDS_JSON'] = needs_raw
        return subprocess.run(
            [
                sys.executable,
                '-B',
                str(GATE_PY),
                '--label',
                label,
                '--warn-seconds',
                '600',
                '--expected',
                *expected,
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_all_success_passes_and_prints_durations(self) -> None:
        needs = _make_needs(EXPECTED_314)
        ok, lines = self.gate.evaluate_gate(needs, EXPECTED_314, warn_seconds=600)
        self.assertTrue(ok)
        joined = '\n'.join(lines)
        for job_id in EXPECTED_314:
            self.assertIn(job_id, joined)
        self.assertNotIn('WARNING:', joined)

        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('GATE PASS', proc.stdout)
        self.assertNotIn('WARNING:', proc.stdout)

    def test_one_failure_fails(self) -> None:
        needs = _make_needs(EXPECTED_314, overrides={'part-3-14-3': {'result': 'failure'}})
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 1)
        self.assertIn('part-3-14-3', proc.stdout)
        self.assertIn('failure', proc.stdout)

    def test_one_cancelled_fails(self) -> None:
        needs = _make_needs(EXPECTED_314, overrides={'part-3-14-4': {'result': 'cancelled'}})
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 1)
        self.assertIn('part-3-14-4', proc.stdout)
        self.assertIn('cancelled', proc.stdout)

    def test_one_skipped_fails(self) -> None:
        needs = _make_needs(EXPECTED_314, overrides={'part-3-14-5': {'result': 'skipped'}})
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 1)
        self.assertIn('part-3-14-5', proc.stdout)
        self.assertIn('skipped', proc.stdout)

    def test_one_missing_fails(self) -> None:
        needs = _make_needs(EXPECTED_314, drop=('part-3-14-6',))
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 1)
        self.assertIn('part-3-14-6', proc.stdout)
        self.assertIn('missing', proc.stdout)

    def test_over_ten_minutes_warns_but_stays_green(self) -> None:
        needs = _make_needs(
            EXPECTED_314,
            overrides={'part-3-14-1': {'result': 'success', 'outputs': {'duration_sec': '601'}}},
        )
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('WARNING:', proc.stdout)
        self.assertIn('part-3-14-1', proc.stdout)

    def test_exactly_ten_minutes_has_no_warning(self) -> None:
        needs = _make_needs(
            EXPECTED_314,
            overrides={'part-3-14-2': {'result': 'success', 'outputs': {'duration_sec': '600'}}},
        )
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn('WARNING:', proc.stdout)

    def test_missing_duration_prints_na(self) -> None:
        needs = _make_needs(
            EXPECTED_314,
            overrides={'part-3-14-1': {'result': 'success', 'outputs': {}}},
        )
        proc = self._run_cli(json.dumps(needs), EXPECTED_314)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('duration=n/a', proc.stdout)

    def test_invalid_or_empty_needs_json_fails(self) -> None:
        for raw in ('', '{not-json', '[]', '{}'):
            with self.subTest(raw=raw):
                proc = self._run_cli(raw, EXPECTED_314)
                self.assertEqual(proc.returncode, 1)

    def test_any_of_all_12_parts_bad_or_missing_fails_gate(self) -> None:
        all_ok = _make_needs(EXPECTED_ALL)
        ok, lines = self.gate.evaluate_gate(all_ok, EXPECTED_ALL, warn_seconds=600)
        self.assertTrue(ok, '\n'.join(lines))

        for job_id in EXPECTED_ALL:
            for status in ('failure', 'cancelled', 'skipped'):
                with self.subTest(job_id=job_id, status=status):
                    needs = _make_needs(EXPECTED_ALL, overrides={job_id: {'result': status}})
                    passed, out = self.gate.evaluate_gate(needs, EXPECTED_ALL, warn_seconds=600)
                    self.assertFalse(passed, '\n'.join(out))
            with self.subTest(job_id=job_id, status='missing'):
                needs = _make_needs(EXPECTED_ALL, drop=(job_id,))
                passed, out = self.gate.evaluate_gate(needs, EXPECTED_ALL, warn_seconds=600)
                self.assertFalse(passed, '\n'.join(out))

    def test_workflow_structure_and_action_wiring(self) -> None:
        workflow_text = WORKFLOW_YML.read_text(encoding='utf-8')
        action_text = ACTION_YML.read_text(encoding='utf-8')

        for trigger in ('  push:', '  pull_request:', '  workflow_dispatch:'):
            self.assertIn(trigger, workflow_text)
        self.assertIn("branches-ignore: ['task/**']", workflow_text)

        jobs = _extract_job_blocks(workflow_text)
        self.assertIn('check', jobs)
        self.assertIn('check-3-9', jobs)
        self.assertIn('up-to-date', jobs)

        for job_id, body in jobs.items():
            with self.subTest(job_id=job_id):
                self.assertIn(f'runs-on: {EXPECTED_RUNS_ON}', body)

        for idx, job_id in enumerate(EXPECTED_314, start=1):
            self.assertIn(job_id, jobs)
            body = jobs[job_id]
            self.assertIn(f'name: part-3.14 ({idx})', body)
            self.assertIn('timeout-minutes: 15', body)
            self.assertIn('./.github/actions/run-check-part', body)
            self.assertIn(f"part: '{idx}/6'", body)

        for idx, job_id in enumerate(EXPECTED_39, start=1):
            self.assertIn(job_id, jobs)
            body = jobs[job_id]
            self.assertIn(f'name: part-3.9 ({idx})', body)
            self.assertIn('timeout-minutes: 15', body)
            self.assertIn('./.github/actions/run-check-part', body)
            self.assertIn(f"part: '{idx}/6'", body)
            self.assertIn("python:3.9-slim-bookworm", body)
            self.assertIn('Prepare Python 3.9 container', body)

        check_body = jobs['check']
        self.assertIn('name: check', check_body)
        self.assertIn('if: ${{ always() }}', check_body)
        check_needs = _extract_needs_list(check_body)
        check_expected = _extract_expected_list(check_body)
        self.assertEqual(check_needs, EXPECTED_ALL)
        self.assertEqual(check_expected, EXPECTED_ALL)
        self.assertEqual(check_needs, check_expected)

        check39_body = jobs['check-3-9']
        self.assertIn('name: check-3.9', check39_body)
        self.assertIn('if: ${{ always() }}', check39_body)
        check39_needs = _extract_needs_list(check39_body)
        check39_expected = _extract_expected_list(check39_body)
        self.assertEqual(check39_needs, EXPECTED_ALL)
        self.assertEqual(check39_expected, EXPECTED_ALL)
        self.assertEqual(check39_needs, check39_expected)

        up_to_date = jobs['up-to-date']
        self.assertIn('scripts/check-up-to-date.sh', up_to_date)
        self.assertIn('tools/public-guard/public_guard.py', up_to_date)

        self.assertIn('duration_sec', action_text)
        self.assertIn('scripts/check.py --part', action_text)
        self.assertIn('GITHUB_OUTPUT', action_text)


if __name__ == '__main__':
    unittest.main()
