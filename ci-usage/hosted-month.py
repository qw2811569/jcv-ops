#!/usr/bin/env python3
"""Read-only GitHub Actions usage for the five JCV repositories."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import re
import subprocess
import sys
import time

REPOS = {
    'P1': 'portfolio-dashboard',
    'P3': 'jcv-podcast',
    'P4': 'jcv-courses',
    'RS': 'jcv-self-media',
    'OPS': 'jcv-ops',
}
OWNER = 'qw2811569'
QUOTA = 2_000
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)
RUN_FIELDS = ('id', 'path', 'event', 'head_sha', 'head_branch', 'created_at',
              'run_started_at', 'status', 'conclusion', 'run_attempt')
JOB_FIELDS = ('id', 'run_id', 'run_attempt', 'name', 'conclusion', 'started_at',
              'completed_at', 'labels')


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def utc_string(value):
    return value.isoformat(timespec='seconds').replace('+00:00', 'Z')


def gh_pages(endpoint, **fields):
    args = ['gh', 'api', '--method', 'GET', '--paginate', '--slurp', endpoint,
            '-f', 'per_page=100']
    for name, value in fields.items():
        args.extend(('-f', f'{name}={value}'))
    for delay in (2, 8, 30, None):
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode == 0:
            return json.loads(result.stdout)
        error = result.stderr.strip()
        retryable = re.search(
            r'HTTP (429|50[234])|secondary rate limit|connection reset|timed out',
            error, re.IGNORECASE,
        )
        if not retryable or delay is None:
            raise RuntimeError(f'{endpoint}: {error}')
        time.sleep(delay)


def unpack(pages, key):
    items = [item for page in pages for item in page[key]]
    by_id = {item['id']: item for item in items}
    expected = pages[0]['total_count']
    if len(by_id) != expected:
        raise RuntimeError(f'{key}: 預期 {expected} 筆，分頁讀到 {len(by_id)} 個 ID')
    return list(by_id.values())


def list_runs(repo, start, end):
    endpoint = f'repos/{OWNER}/{repo}/actions/runs'
    runs = {}

    def collect(lower, upper):
        bounds = f'{utc_string(lower)}..{utc_string(upper - SECOND)}'
        pages = gh_pages(endpoint, created=bounds)
        # GitHub caps a filtered result at 1,000 runs.
        if pages[0]['total_count'] >= 1000:
            seconds = int((upper - lower).total_seconds())
            if seconds < 2:
                raise RuntimeError(f'{repo}: {bounds} 超過分頁上限')
            middle = lower + timedelta(seconds=seconds // 2)
            collect(lower, middle)
            collect(middle, upper)
            return
        for run in unpack(pages, 'workflow_runs'):
            if lower <= timestamp(run['created_at']) < upper:
                runs[run['id']] = run
            else:
                raise RuntimeError(f'{repo}: run {run["id"]} 不在查詢區間 {bounds}')

    while start < end:
        upper = min(start + 3 * DAY, end)
        collect(start, upper)
        start = upper
    return sorted(runs.values(), key=lambda run: (run['created_at'], run['id']))


def list_jobs(repo, run):
    endpoint = f'repos/{OWNER}/{repo}/actions/runs/{run["id"]}/jobs'
    return unpack(gh_pages(endpoint, filter='all'), 'jobs')


def project(fields, item):
    return {field: item.get(field) for field in fields}


def classify(job, start, end):
    started = job.get('started_at')
    completed = job.get('completed_at')
    if job.get('conclusion') == 'skipped':
        return 'skipped', 0
    if job.get('status') != 'completed' or not completed or timestamp(completed) > end:
        return 'unfinishedAtCutoff', 0
    if not job.get('runner_id') and not job.get('runner_name'):
        return 'noRunner', 0
    if not started or timestamp(started) < start:
        return 'invalidTiming', 0
    seconds = (timestamp(completed) - timestamp(started)).total_seconds()
    if seconds < 0:
        return 'invalidTiming', 0
    labels = {label.lower() for label in job.get('labels', [])}
    if 'self-hosted' in labels:
        return 'selfHosted', 0
    if job.get('runner_group_name') == 'GitHub Actions':
        return 'hosted', max(1, math.ceil(seconds / 60))
    return 'unknownRunner', 0


def usage(repo, start, end, pool):
    runs = list_runs(repo, start, end)
    jobs_by_run = pool.map(lambda run: list_jobs(repo, run), runs)
    counts = Counter()
    hosted_jobs = []
    workflow_totals = defaultdict(Counter)
    for run, jobs in zip(runs, jobs_by_run):
        for job in jobs:
            kind, minutes = classify(job, start, end)
            counts[kind] += 1
            if kind == 'hosted':
                hosted_jobs.append({**project(JOB_FIELDS, job), 'minutes': minutes})
                workflow_totals[run['path']][job['name']] += minutes
    return {
        'repo': f'{OWNER}/{repo}',
        'minutes': sum(job['minutes'] for job in hosted_jobs),
        'counts': dict(counts),
        'runs': [project(RUN_FIELDS, run) for run in runs],
        'hostedJobs': hosted_jobs,
        'byWorkflowJob': {path: dict(jobs) for path, jobs in workflow_totals.items()},
    }


def report(repos, start, end, next_month):
    total = sum(repo['minutes'] for repo in repos.values())
    projection = math.ceil(total * (next_month - start) / (end - start))
    percent = total / QUOTA * 100
    known_x64 = {'ubuntu-latest', 'ubuntu-22.04', 'ubuntu-24.04', 'ubuntu-26.04'}
    comparable = all(
        len(job['labels']) == 1 and job['labels'][0].lower() in known_x64
        for repo in repos.values() for job in repo['hostedJobs']
    )
    incomplete = any(repo['counts'].get(reason) for repo in repos.values()
                     for reason in ('unknownRunner', 'invalidTiming'))
    alert = (f'警告｜本月建立的 run 約用免費額度 {percent:.1f}%'
             if comparable and percent >= 80 else None)
    if not comparable or incomplete:
        alert = '警告｜跑機類型或工時有未分類資料，請核對帳單'
    return {
        'alert': alert,
        'coverage': {
            'basis': 'jobs completed by the cutoff in runs created this UTC month',
            'includesEarlierRunsRerunThisMonth': False,
            'isAccountBillingTotal': False,
        },
        'windowStartUtc': utc_string(start),
        'cutoffUtc': utc_string(end),
        'projectionEndUtc': utc_string(next_month),
        'minutes': total,
        'projectedMinutes': projection,
        'estimatedPercent': percent if comparable and not incomplete else None,
        'quotaLinuxX64Minutes': QUOTA,
        'repos': repos,
    }


def print_report(result):
    minutes = result['minutes']
    percent = result['estimatedPercent']
    quota = f'（約 {percent:.1f}%）' if percent is not None else ''
    level = ''
    if percent is not None and percent >= 80:
        level = f'警告（已達 {90 if percent >= 90 else 80}%）｜'
    elif result['alert']:
        level = result['alert'] + '｜'
    print(f'{level}本月建立的 CI run 已用 {minutes:,} 雲端分鐘{quota}，'
          f'按同一口徑估月底 {result["projectedMinutes"]:,} 分鐘。')
    print(f'UTC {result["windowStartUtc"]} 至 {result["cutoffUtc"]}。'
          '按五庫已完成工作的時間估算。上月以前建立的 run 即使本月重跑也未納入，完整用量請核對帳單。')
    for key, repo in sorted(result['repos'].items(), key=lambda item: -item[1]['minutes']):
        print(f'  {key:<3} {repo["minutes"]:>6,} 分鐘  {repo["repo"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='輸出逐 workflow、job 與 run 的查詢資料')
    args = parser.parse_args()
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end.replace(day=1, hour=0, minute=0, second=0)
    next_month = (start.replace(day=28) + 4 * DAY).replace(day=1)
    if end == start:
        parser.error('本月剛開始，過一秒再查')
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            repos = {key: usage(name, start, end, pool) for key, name in REPOS.items()}
        result = report(repos, start, end, next_month)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f'錯誤｜本月用量未取齊。{exc}', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print_report(result)
    return 0


if __name__ == '__main__':
    sys.exit(main())
