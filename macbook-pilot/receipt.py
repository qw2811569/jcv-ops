#!/usr/bin/env python3
"""Collect the two completed OPS-39 jobs using GitHub GET requests."""
import argparse
from datetime import datetime
import json
import re
import subprocess
import sys

REPO = "qw2811569/jcv-ops"
WORKFLOW = ".github/workflows/ops36-pilot.yml"
LABEL_PREFIX = "ops36-m6-check-"
HOSTED_LABEL = "ubuntu-24.04"
SHA = r"[0-9a-f]{40}"
RUNNER = r"ops39-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
IDENTITY = re.compile(rf"^OPS39_IDENTITY ({SHA}) ({SHA}) ({SHA}) (x86_64|aarch64)$", re.M)


class ReceiptError(ValueError):
    pass


def need(condition, message):
    if not condition:
        raise ReceiptError(message)


def runner_label(name):
    need(name and re.fullmatch(RUNNER, name), "runner 名稱格式不符")
    return LABEL_PREFIX + name


def api_get(endpoint, paginate=False, raw=False):
    args = ["gh", "api", "--hostname", "github.com", "--method", "GET",
            "-H", "X-GitHub-Api-Version: 2026-03-10"]
    if paginate:
        args += ["--paginate", "--slurp"]
    result = subprocess.run([*args, f"repos/{REPO}/{endpoint}".rstrip("/")], check=False,
                            capture_output=True, text=True, timeout=60)
    # The job log and gh diagnostics can contain credentials. Print selected fields only.
    need(result.returncode == 0, f"GitHub GET 失敗（{endpoint}）")
    return result.stdout if raw else json.loads(result.stdout)


def duration(start, end):
    seconds = (datetime.fromisoformat(end.replace("Z", "+00:00")) -
               datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    need(seconds >= 0, "GitHub 時間順序不符")
    return seconds


def job_evidence(log):
    # The API job log prefixes each line with a UTC timestamp.
    log = re.sub(r"^\d{4}-\d{2}-\d{2}T\S+Z[ \t]+", "", log, flags=re.M)
    identity = IDENTITY.findall(log)
    syntax = re.findall(r"^Syntax PASS: \.py=(\d+), \.sh=(\d+), \.mjs=(\d+)$", log, re.M)
    rss = re.findall(r"^OPS39_MAX_RSS_KIB (\d+)$", log, re.M)
    python_counts = re.findall(r"^Ran (\d+) tests? in [\d.]+s$", log, re.M)
    node_counts = re.findall(r"^(?:#|ℹ) tests (\d+)$", log, re.M)
    python_skips = re.findall(r"^OK \([^\n]*\bskipped=(\d+)[^\n]*\)$", log, re.M)
    node_skips = re.findall(r"^(?:#|ℹ) skipped (\d+)$", log, re.M)
    return {
        "identity": identity[0] if len(identity) == 1 else None,
        "syntaxFiles": dict(zip(("python", "bash", "node"), map(int, syntax[0]))) if len(syntax) == 1 else None,
        "pythonTests": sum(map(int, python_counts)) if python_counts else None,
        "nodeTests": sum(map(int, node_counts)) if node_counts else None,
        "pythonSkipped": sum(map(int, python_skips)),
        "nodeSkipped": sum(map(int, node_skips)),
        "checkMaxRssKiB": int(rss[0]) if len(rss) == 1 else None,
        "checkPassLine": "jcv-ops checks PASS" in log.splitlines(),
    }


def get_run(get, lane, run_id, sha, tag, request_id=None):
    run = get(f"actions/runs/{run_id}")
    need(run["id"] == run_id and run["head_sha"] == sha and run.get("head_branch") in (None, tag)
         and run["event"] == "workflow_dispatch" and run["path"].split("@", 1)[0] == WORKFLOW
         and run["run_attempt"] == 1, f"{lane} run 的版本、觸發方式或重跑次數不符")
    if request_id is not None:
        need(run["display_title"] == f"OPS-39 {lane} {request_id}", "run 與本輪派工識別不符")
    return run


def get_jobs(get, run_id):
    pages = get(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100", paginate=True)
    return [job for page in pages for job in page["jobs"]]


def read_lane(get, lane, run_id, sha, tree, tag, runner_name=None, runner_id=None, request_id=None):
    run = get_run(get, lane, run_id, sha, tag, request_id)
    need(run["status"] == "completed", f"{lane} run 尚未結束")
    jobs = get_jobs(get, run_id)
    need(len(jobs) <= 1, f"{lane} 應只有一個 job")
    result = {"runId": run_id, "runConclusion": run["conclusion"],
              "headSha": run["head_sha"], "workflowRef": tag, "verified": False}
    if not jobs:
        return result
    job = jobs[0]
    need(job["run_id"] == run_id and job["head_sha"] == sha and
         job["name"] == f"OPS check ({lane})" and job["status"] == "completed",
         f"{lane} job 與 run 不符")

    labels = job["labels"]
    assigned = bool(job.get("runner_name"))
    expected_labels = [HOSTED_LABEL] if lane == "hosted" else [runner_label(runner_name)]
    need((not assigned and not labels) or [label.lower() for label in labels] == expected_labels,
         f"{lane} job 標籤不符")
    if lane == "mac" and assigned:
        need(runner_id is not None, "缺少 GitHub 登記 ID 收據，無法確認 Mac 接單身分")
        need(job["runner_name"] == runner_name and job["runner_id"] == runner_id,
             "Mac job 接單的 runner 與本輪登記不符")
    result.update({
        "jobId": job["id"],
        "runnerId": job.get("runner_id"),
        "runnerName": job.get("runner_name"),
        "labels": labels,
        "jobConclusion": job["conclusion"],
        "jobSeconds": duration(job["started_at"], job["completed_at"])
        if assigned and job.get("started_at") and job.get("completed_at") else None,
        "queueSeconds": duration(run["created_at"], job["started_at"])
        if assigned and job.get("started_at") else None,
    })
    if not assigned:
        return result
    evidence = job_evidence(get(f"actions/jobs/{job['id']}/logs", raw=True))
    identity = evidence.pop("identity")
    if identity:
        result.update(zip(("workflowSha", "checkoutSha", "checkoutTree", "machine"), identity))
    result.update(evidence)
    machine = "aarch64" if lane == "mac" else "x86_64"
    check_steps = [step for step in job["steps"] if step["name"] == "執行 OPS check"]
    result["verified"] = (
        identity == (sha, sha, tree, machine)
        and run["conclusion"] == job["conclusion"] == "success"
        and len(check_steps) == 1 and check_steps[0]["conclusion"] == "success"
        and result["jobSeconds"] is not None and result["jobSeconds"] <= 600
        and result["checkPassLine"] and result["checkMaxRssKiB"] is not None
        and all(result[key] is not None for key in ("syntaxFiles", "pythonTests", "nodeTests"))
    )
    return result


def compare(get, sha, tree, tag, hosted_id, mac_id, runner_name, runner_id=None,
            hosted_request=None, mac_request=None):
    need(hosted_id > 0 and mac_id > 0 and hosted_id != mac_id
         and (runner_id is None or runner_id > 0),
         "run ID 或 runner ID 不符")
    hosted = read_lane(get, "hosted", hosted_id, sha, tree, tag, request_id=hosted_request)
    mac = read_lane(get, "mac", mac_id, sha, tree, tag, runner_name, runner_id, mac_request)
    counts = ("syntaxFiles", "pythonTests", "nodeTests", "pythonSkipped", "nodeSkipped")
    return {
        "repo": REPO,
        "hosted": hosted,
        "mac": mac,
        "verified": hosted["verified"] and mac["verified"]
        and all(hosted[key] == mac[key] for key in counts),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--hosted", type=int, required=True)
    parser.add_argument("--mac", type=int, required=True)
    parser.add_argument("--runner-name", required=True)
    parser.add_argument("--runner-id", type=int, required=True)
    args = parser.parse_args()
    try:
        need(re.fullmatch(SHA, args.sha) and re.fullmatch(SHA, args.tree), "SHA 格式不符")
        need(args.tag == f"ops39-pilot-{args.sha[:12]}", "固定 tag 格式不符")
        need(re.fullmatch(RUNNER, args.runner_name), "runner 名稱格式不符")
        receipt = compare(api_get, args.sha, args.tree, args.tag, args.hosted, args.mac,
                          args.runner_name, args.runner_id)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0 if receipt["verified"] else 1
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as error:
        # Do not print an exception that can include raw response bytes.
        print(str(error) if isinstance(error, ReceiptError) else "無法讀回試跑資料", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
