#!/usr/bin/env python3
"""Test the time window, job accounting and quota alerts without GitHub access."""

from contextlib import redirect_stdout
from datetime import timedelta
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('hosted_month', Path(__file__).with_name('hosted-month.py'))
MONTH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MONTH)
START = MONTH.timestamp('2026-11-01T00:00:00Z')
END = START + timedelta(days=20)
NEXT = START + timedelta(days=30)


def job(**overrides):
    return {
        'id': 123,
        'run_id': 321,
        'name': 'check',
        'status': 'completed',
        'conclusion': 'cancelled',
        'started_at': '2026-11-01T00:00:00Z',
        'completed_at': '2026-11-01T00:01:01Z',
        'runner_id': 99,
        'runner_group_name': 'GitHub Actions',
        'labels': ['ubuntu-latest'],
        **overrides,
    }


class HostedMonth(unittest.TestCase):
    def test_bills_completed_jobs_individually_including_cancelled_and_failed(self):
        self.assertEqual(MONTH.classify(job(), START, END), ('hosted', 2))
        failed = job(conclusion='failure', completed_at='2026-11-01T00:00:00Z')
        self.assertEqual(MONTH.classify(failed, START, END), ('hosted', 1))
        self.assertEqual(MONTH.classify(job(completed_at=MONTH.utc_string(END)), START, END),
                         ('hosted', 28_800))

    def test_excludes_self_hosted_skipped_unassigned_or_unfinished(self):
        cases = [
            (job(labels=['SELF-HOSTED', 'jcv-code-dev-ci']), 'selfHosted'),
            (job(conclusion='skipped'), 'skipped'),
            (job(runner_id=None), 'noRunner'),
            (job(status='in_progress', completed_at=None), 'unfinishedAtCutoff'),
            (job(completed_at=MONTH.utc_string(END + MONTH.SECOND)), 'unfinishedAtCutoff'),
            (job(completed_at='2026-10-31T23:59:59Z'), 'invalidTiming'),
            (job(runner_group_name='Unknown'), 'unknownRunner'),
        ]
        for row, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(MONTH.classify(row, START, END), (expected, 0))

    def test_deduplicates_jobs_by_id_but_preserves_each_attempt_and_refuses_truncation(self):
        first = job(run_attempt=1)
        second = job(id=124, run_attempt=2)
        pages = [{'total_count': 2, 'jobs': [first]},
                 {'total_count': 2, 'jobs': [first, second]}]
        self.assertEqual(MONTH.unpack(pages, 'jobs'), [first, second])
        with self.assertRaisesRegex(RuntimeError, '分頁讀到 1 個 ID'):
            MONTH.unpack(pages[:1], 'jobs')

    def test_splits_at_github_cap_without_double_counting_boundary_seconds(self):
        ranges = []

        def pages(endpoint, created):
            self.assertTrue(endpoint.endswith('/actions/runs'))
            ranges.append(created)
            if len(ranges) == 1:
                return [{'total_count': 1000, 'workflow_runs': []}]
            lower = created.split('..')[0]
            return [{'total_count': 1, 'workflow_runs': [{'id': len(ranges), 'created_at': lower}]}]

        with patch.object(MONTH, 'gh_pages', side_effect=pages):
            runs = MONTH.list_runs('jcv-ops', START, START + 2 * MONTH.SECOND)
        self.assertEqual([r['id'] for r in runs], [2, 3])
        self.assertEqual(ranges, [
            '2026-11-01T00:00:00Z..2026-11-01T00:00:01Z',
            '2026-11-01T00:00:00Z..2026-11-01T00:00:00Z',
            '2026-11-01T00:00:01Z..2026-11-01T00:00:01Z',
        ])

    def test_first_line_shows_80_or_90_percent_and_mixed_runners_warn(self):
        for minutes, warning in [(1599, '本月'), (1600, '警告（已達 80%）'), (1800, '警告（已達 90%）')]:
            sample = {'minutes': minutes, 'hostedJobs': [job()], 'counts': {}, 'repo': 'repo'}
            result = MONTH.report({'OPS': sample}, START, END, NEXT)
            with redirect_stdout(io.StringIO()) as stdout:
                MONTH.print_report(result)
            self.assertTrue(stdout.getvalue().startswith(warning))
            self.assertIn('本月建立的 CI run 已用', stdout.getvalue().splitlines()[0])
            self.assertIn('上月以前建立的 run 即使本月重跑也未納入', stdout.getvalue())
            self.assertFalse(result['coverage']['includesEarlierRunsRerunThisMonth'])
            self.assertFalse(result['coverage']['isAccountBillingTotal'])
            self.assertEqual(result['projectedMinutes'], (minutes * 3 + 1) // 2)
        sample['hostedJobs'] = [job(labels=['windows-latest'])]
        self.assertIsNone(MONTH.report({'OPS': sample}, START, END, NEXT)['estimatedPercent'])


if __name__ == '__main__':
    unittest.main()
