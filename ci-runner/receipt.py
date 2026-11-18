#!/usr/bin/python3
"""外層以唯讀 gh API 收集 exact SHA 的自架 CI 收據；失敗也保留 JSON。"""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import manage

REQUIRED = {'jcv-podcast': ('podcast-ci.yml', {'fast', 'app-python313'}),
            'jcv-courses': ('p4-ci.yml', {'quick-checks', 'imap-tests'}),
            'jcv-ops': ('check.yml', {'check'})}


def api(path):
    return json.loads(subprocess.run(['gh', 'api', path], check=True, text=True,
                                     capture_output=True).stdout)


def pages(path, key):
    result = []
    for page in range(1, 101):
        data = api(path + ('&' if '?' in path else '?') + f'per_page=100&page={page}')
        result.extend(data[key])
        if len(data[key]) < 100:
            return result
    raise RuntimeError('超過分頁上限，不宣稱完整收據')


def collect(repo, run_id, expected_sha):
    prefix = f'repos/{manage.OWNER}/{repo}/actions'
    current = pages(prefix + '/runners', 'runners')
    workflow = api(prefix + f'/runs/{run_id}')
    jobs = pages(prefix + f'/runs/{run_id}/attempts/{workflow["run_attempt"]}/jobs', 'jobs')
    runners = [{key: runner.get(key) for key in ('id', 'name', 'status', 'busy', 'labels')}
               for runner in current]
    assigned = {runner['id']: runner for runner in current}
    allowed_names = {manage.name(i) for i in manage.INSTANCES if manage.repository(i) == repo}
    errors = []
    if repo in REQUIRED:
        filename, required = REQUIRED[repo]
        if workflow.get('path', '').split('@')[0] != '.github/workflows/' + filename:
            errors.append('不是指定的驗收 workflow')
        missing = required - {job['name'] for job in jobs}
        if missing:
            errors.append('缺少必要 job: ' + ','.join(sorted(missing)))
    if workflow['head_sha'] != expected_sha:
        errors.append('workflow head_sha 不符')
    if workflow['status'] != 'completed' or workflow['conclusion'] != 'success':
        errors.append('workflow 尚未 completed/success')
    receipts = []
    for job in jobs:
        if job['conclusion'] == 'skipped':
            errors.append(job['name'] + ': skipped 不能作為完整驗收')
            receipts.append({'name': job['name'], 'status': 'skipped; not proven', 'url': job['html_url']})
            continue
        runner = assigned.get(job.get('runner_id'), {})
        if job['status'] != 'completed' or job['conclusion'] != 'success':
            errors.append(job['name'] + ': 尚未成功')
        if job.get('runner_name') not in allowed_names or runner.get('name') != job.get('runner_name'):
            errors.append(job['name'] + ': 不是本票自架 runner')
        actual = {label['name'].lower() for label in runner.get('labels', [])}
        if actual != set(manage.labels(repo)) or runner.get('status') != 'online':
            errors.append(job['name'] + ': runner labels 或在線狀態不符')
        elapsed = None
        if job.get('started_at') and job.get('completed_at'):
            elapsed = (dt.datetime.fromisoformat(job['completed_at'].replace('Z', '+00:00')) -
                       dt.datetime.fromisoformat(job['started_at'].replace('Z', '+00:00'))).total_seconds()
        if elapsed is None or elapsed < 0:
            errors.append(job['name'] + ': 缺少有效起訖時間')
        receipts.append({'name': job['name'], 'url': job['html_url'], 'runner': job.get('runner_name'),
                         'runnerId': job.get('runner_id'), 'labels': sorted(actual),
                         'startedAt': job.get('started_at'), 'completedAt': job.get('completed_at'),
                         'seconds': elapsed, 'conclusion': job['conclusion']})
    if not any(item.get('runner') in allowed_names for item in receipts):
        errors.append('沒有任何本票 runner 的實際 job')
    return {'at': dt.datetime.now(dt.timezone.utc).isoformat(), 'repo': repo,
            'sha': workflow['head_sha'], 'runAttempt': workflow['run_attempt'], 'url': workflow['html_url'],
            'runners': runners, 'jobs': receipts, 'errors': errors,
            'status': 'PASS' if not errors else 'FAIL',
            'notProven': ['本收據不含主機隔離、slice 實測與回退；需附原生收據',
                          'skipped job 不算驗收成功']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', choices=manage.REPOS)
    parser.add_argument('run_id', type=int)
    parser.add_argument('--expect-sha', required=True)
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{40}', args.expect_sha) or args.run_id < 1:
        parser.error('需有效 run ID 與完整 SHA')
    result = collect(args.repo, args.run_id, args.expect_sha)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError):
        print('FAIL: 無法取得完整 GitHub 收據；不輸出 API 錯誤內容。', file=sys.stderr)
        sys.exit(1)
