#!/usr/bin/env python3
"""Aggregate parallel CI check part results and warn on slow parts."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return 'n/a'
    rounded = int(round(seconds))
    minutes, rem = divmod(rounded, 60)
    return f'{rounded}s ({minutes}m{rem:02d}s)'


def _parse_duration(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = float(text)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        parsed = float(value)
    else:
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def evaluate_gate(
    needs: object,
    expected: list[str],
    *,
    warn_seconds: int = 600,
    label: str = '',
) -> tuple[bool, list[str]]:
    if not expected or len(set(expected)) != len(expected):
        return False, ['GATE FAIL: expected job list must be non-empty and unique']
    if not isinstance(needs, dict):
        return False, ['GATE FAIL: needs payload must be a JSON object']

    lines: list[str] = []
    failures: list[str] = []
    expected_set = set(expected)

    for job_id in expected:
        entry = needs.get(job_id)
        if not isinstance(entry, dict):
            lines.append(f'{job_id}: result=missing duration=n/a')
            failures.append(f'{job_id}: missing')
            continue
        raw_result = entry.get('result')
        result = raw_result if isinstance(raw_result, str) and raw_result else 'missing'
        outputs = entry.get('outputs')
        duration = _parse_duration(outputs.get('duration_sec')) if isinstance(outputs, dict) else None
        lines.append(f'{job_id}: result={result} duration={format_duration(duration)}')
        if duration is not None and duration > warn_seconds:
            lines.append(
                f'WARNING: {job_id} took {format_duration(duration)} (> {warn_seconds}s / 10m)'
            )
        if result != 'success':
            failures.append(f'{job_id}: {result}')

    for job_id in sorted(set(needs.keys()) - expected_set):
        entry = needs.get(job_id)
        raw_result = entry.get('result') if isinstance(entry, dict) else None
        result = raw_result if isinstance(raw_result, str) and raw_result else 'missing'
        lines.append(f'{job_id} (unexpected): result={result}')
        if result != 'success':
            failures.append(f'{job_id} (unexpected): {result}')

    prefix = f'[{label}] ' if label else ''
    if failures:
        lines.append(f'{prefix}GATE FAIL: ' + ', '.join(failures))
        return False, lines
    lines.append(f'{prefix}GATE PASS ({len(expected)}/{len(expected)} parts succeeded)')
    return True, lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Verify all parallel check parts succeeded.')
    parser.add_argument('--expected', nargs='+', required=True, help='Expected job IDs from needs.')
    parser.add_argument('--needs-json', default=None, help='Raw JSON for GitHub Actions needs context.')
    parser.add_argument('--warn-seconds', type=int, default=600, help='Warn when a part exceeds this duration.')
    parser.add_argument('--label', default='', help='Optional label for summary output.')
    args = parser.parse_args(argv)

    raw_json = args.needs_json if args.needs_json is not None else os.environ.get('NEEDS_JSON', '')
    if not raw_json.strip():
        print('GATE FAIL: invalid needs JSON (empty)', flush=True)
        return 1
    try:
        needs = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        print(f'GATE FAIL: invalid needs JSON ({exc})', flush=True)
        return 1

    ok, lines = evaluate_gate(needs, args.expected, warn_seconds=args.warn_seconds, label=args.label)
    for line in lines:
        print(line, flush=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
