#!/usr/bin/env python3
"""Run the fixed OPS-39 dispatches from the Mac account signed in to GitHub."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import uuid

from receipt import (
    LABEL_PREFIX, REPO, SHA, WORKFLOW, ReceiptError, api_get, compare, get_jobs, get_run,
    need, read_lane, runner_label,
)

STATE = Path.home() / ".ops39-control"
PILOT_FILE = Path(WORKFLOW).name
PILOT_RUNS = f"actions/workflows/{PILOT_FILE}/runs"


def local_git(*args):
    return subprocess.check_output(["/usr/bin/git", *args], text=True, stderr=subprocess.DEVNULL).strip()


def api_post(endpoint, body):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "POST",
         "-H", "X-GitHub-Api-Version: 2026-03-10", f"repos/{REPO}/{endpoint}", "--input", "-"],
        input=json.dumps(body), capture_output=True, text=True, timeout=60)
    need(result.returncode == 0, f"GitHub POST 失敗（{endpoint}）。先去 GitHub 確認是否已建立，勿重送。")
    return json.loads(result.stdout)


def save_record(name, data, *, replace=False):
    # Publish complete bytes in one filesystem operation. The default must never
    # replace a record, especially the guard written before a GitHub POST.
    file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE,
                                       prefix=".pending-", delete=False)
    temporary = Path(file.name)
    try:
        with file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        if replace:
            os.replace(temporary, STATE / name)
        else:
            os.link(temporary, STATE / name)
    finally:
        temporary.unlink(missing_ok=True)


def load(name):
    return json.loads((STATE / name).read_text(encoding="utf-8"))


def runners():
    return [item for page in api_get("actions/runners?per_page=100", paginate=True)
            for item in page["runners"]]


def labels(runner):
    return sorted(label["name"].lower() for label in runner["labels"])


def pilot_runner(runner):
    return any(label == LABEL_PREFIX.rstrip("-") or label.startswith(LABEL_PREFIX) for label in labels(runner))


def snapshot(exclude_id=None):
    repo = api_get("")
    need(repo["private"] and repo["full_name"] == REPO and repo["default_branch"] == "main"
         and repo["owner"]["type"] == "User",
         "只接受原本的 jcv-ops 私庫與 main")
    fork = api_get("actions/permissions/fork-pr-workflows-private-repos")
    need(fork["run_workflows_from_fork_pull_requests"] is False, "私庫 fork PR workflow 沒有停用")
    variables = api_get("actions/variables?per_page=100", paginate=True)
    route = [item["value"].lower() == "true" for page in variables for item in page["variables"]
             if item["name"] == "CI_HOSTED_AVAILABLE"]
    writers = {item["login"]
               for page in api_get("collaborators?affiliation=all&per_page=100", paginate=True)
               for item in page if item["permissions"]["push"]}
    writers.add(repo["owner"]["login"])
    check_workflow = api_get("actions/workflows/check.yml")
    need(check_workflow["path"] == ".github/workflows/check.yml", "現役 workflow 檔名不符")
    # The repo variable's value is never copied to the receipt.
    return {
        "checkWorkflowBlob": api_get("contents/.github/workflows/check.yml?ref=main")["sha"],
        "checkWorkflowState": check_workflow["state"],
        "checkHostedSwitch": route,
        "forkWorkflowsEnabled": False,
        "writeUsers": sorted(writers),
        "existingRunners": sorted([
            {"id": item["id"], "name": item["name"], "labels": labels(item)}
            for item in runners() if item["id"] != exclude_id
        ], key=lambda item: item["id"]),
    }


def check_tag(state):
    tag = api_get(f"git/ref/tags/{state['tag']}")
    need(tag["object"]["type"] == "commit" and tag["object"]["sha"] == state["sha"], "固定 tag 已漂移")
    workflow = api_get(f"actions/workflows/{PILOT_FILE}")
    need(workflow["path"] == WORKFLOW and workflow["state"] == "active",
         "手動試跑 workflow 尚未在 main 啟用")


def prepare(sha):
    need(re.fullmatch(SHA, sha), "請使用 Assistant 提供的合併後完整 SHA")
    need(local_git("rev-parse", "HEAD") == sha, "本機請先切到該 SHA")
    need(api_get(f"compare/{sha}...main")["status"] in {"ahead", "identical"},
         "指定提交尚未進 main")
    tree = local_git("rev-parse", f"{sha}^{{tree}}")
    local_git("cat-file", "-e", f"{sha}:{WORKFLOW}")
    initial = api_get(f"{PILOT_RUNS}?event=workflow_dispatch&status=completed&per_page=1")
    need(initial["total_count"] > 0, "請先依第 2 段建立預設分支的空白派工紀錄")
    before = snapshot()
    need(not any(pilot_runner(item) for item in runners()),
         "已有試跑標籤的 runner，先查清它的 ID")
    print("有 repo 寫權的帳號：" + ", ".join(before["writeUsers"]))
    answer = input("確認這些人可信、試跑期間已協調暫停派工或改 CI，且免費額度足夠，請輸入 YES：")
    need(answer == "YES", "尚未確認，未建立 tag")
    STATE.mkdir(mode=0o700, exist_ok=False)
    state = {"sha": sha, "tree": tree, "tag": f"ops39-pilot-{sha[:12]}", "before": before}
    save_record("before.json", state)
    api_post("git/refs", {"ref": f"refs/tags/{state['tag']}", "sha": sha})
    check_tag(state)
    print(f"固定 tag 已建立：{state['tag']}。")


def dispatch(state, lane, record):
    check_tag(state)
    record = {**record, "requestId": uuid.uuid4().hex}
    save_record(f"{lane}-requested.json", record)
    print(f"本輪 Actions 標題：OPS-39 {lane} {record['requestId']}", flush=True)
    response = api_post(f"actions/workflows/{PILOT_FILE}/dispatches", {
        "ref": state["tag"],
        "inputs": {"target": lane, "expected_sha": state["sha"], "expected_tree": state["tree"],
                   "request_id": record["requestId"], "runner_name": record.get("runnerName", "")},
    })
    remember_run(lane, record, response["workflow_run_id"])


def remember_run(lane, record, run_id, *, recover=False):
    need(type(run_id) is int and run_id > 0, "缺少有效 run ID，請上網核對，勿重送")
    name = f"{lane}.json"
    data = {**record, "runId": run_id}
    path = STATE / name
    if recover and path.exists():
        need(path.is_file() and not path.is_symlink(), "本機收據路徑不符")
        try:
            existing = load(name)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # GET already matched this run against the original dispatch nonce.
            # Keep the incomplete bytes for diagnosis.
            os.link(path, STATE / f"{name}.partial-{uuid.uuid4().hex}")
            save_record(name, data, replace=True)
        else:
            need(existing == data, "本機已有另一筆有效收據，先保留原檔")
    else:
        save_record(name, data)
    print(f"{lane} run ID = {run_id}")
    print(f"https://github.com/{REPO}/actions/runs/{run_id}")


def valid_baseline(state):
    check_tag(state)
    record = load("hosted.json")
    hosted = read_lane(api_get, "hosted", record["runId"], state["sha"], state["tree"],
                       state["tag"], request_id=record["requestId"])
    print(json.dumps(hosted, ensure_ascii=False))
    need(hosted["verified"], "hosted 結果未證實，保持 Mac runner 停止")


def pending_runs():
    pages = api_get(f"{PILOT_RUNS}?event=workflow_dispatch&per_page=100", paginate=True)
    return {run["id"] for page in pages for run in page["workflow_runs"] if run["status"] != "completed"}


def mac_dispatch(state, name):
    label = runner_label(name)
    need(not pending_runs(), "已有未完的試跑工作，先查 run ID")
    need(snapshot() == state["before"], "現役 CI 設定或 runner 清單已變動")
    need(not any(item["name"] == name or pilot_runner(item) for item in runners()),
         "試跑 runner 已存在，暫停派工")
    dispatch(state, "mac", {"runnerName": name, "runnerLabel": label})


def matching_mac_jobs(state, record, run_id):
    jobs = get_jobs(api_get, run_id)
    need(len(jobs) <= 1, "Mac run 應只有一個 job")
    for job in jobs:
        assigned = bool(job.get("runner_name"))
        job_labels = [value.lower() for value in job["labels"]]
        unassigned_terminal = job["status"] == "completed" and not assigned and not job_labels
        need(job["run_id"] == run_id and job["head_sha"] == state["sha"] and job["name"] == "OPS check (mac)"
             and (job_labels == [record["runnerLabel"]] or unassigned_terminal)
             and job.get("runner_name") in (None, "", record["runnerName"]),
             "Mac job 版本、runner 或專用標籤不符")
    return jobs


def queued_mac(state, exclude_runner_id=None):
    record = load("mac.json")
    run_id = record["runId"]
    run = get_run(api_get, "mac", run_id, state["sha"], state["tag"], record["requestId"])
    need(run["status"] != "completed" and pending_runs() == {run_id},
         "只接受本輪這筆尚未結束的待領工作")
    jobs = matching_mac_jobs(state, record, run_id)
    need(len(jobs) == 1 and jobs[0]["status"] == "queued" and not jobs[0].get("runner_name"),
         "本輪指定 job 尚未進入待領狀態，稍後再查")
    need(snapshot(exclude_id=exclude_runner_id) == state["before"], "現役 CI 設定或 runner 清單已變動")
    return record


def pre_register(state):
    record = queued_mac(state)
    run_id = record["runId"]
    print(f"可登記 {record['runnerName']}，待領 run ID {run_id}，標籤 {record['runnerLabel']}。")


def confirm_runner(state, value):
    need(re.fullmatch(r"[1-9][0-9]*", value), "請輸入 guest 顯示的 GitHub runner ID")
    runner_id = int(value)
    mac = queued_mac(state, exclude_runner_id=runner_id)
    runner = api_get(f"actions/runners/{runner_id}")
    need(runner["id"] == runner_id and runner["name"] == mac["runnerName"]
         and labels(runner) == [mac["runnerLabel"]] and runner["status"] == "offline"
         and runner["busy"] is False, "GitHub 登記 ID、名稱、標籤或狀態不符")
    registration = {"runnerId": runner_id, "runnerName": mac["runnerName"],
                    "runId": mac["runId"], "requestId": mac["requestId"]}
    try:
        save_record("runner.json", registration)
    except FileExistsError:
        need(load("runner.json") == registration, "已有不同的登記收據，先保留原檔")
    print(f"已核對登記 ID {runner_id}，請交付 {mac['runnerName']} 的唯讀確認檔。")


def recorded_runner_id(mac):
    runner = load("runner.json")
    keys = ("runnerName", "runId", "requestId")
    need(all(runner[key] == mac[key] for key in keys) and type(runner["runnerId"]) is int
         and runner["runnerId"] > 0, "runner 登記收據與本輪派工不符")
    return runner["runnerId"]


def recover(state, lane, run_id):
    need(lane in {"hosted", "mac"} and run_id > 0, "請提供 hosted／mac 及正確 run ID")
    check_tag(state)
    record = load(f"{lane}-requested.json")
    get_run(api_get, lane, run_id, state["sha"], state["tag"], record["requestId"])
    if lane == "mac":
        matching_mac_jobs(state, record, run_id)
    remember_run(lane, record, run_id, recover=True)


def closeread(state, name):
    request = STATE / "mac-requested.json"
    if request.exists():
        expected_name = load(request.name)["runnerName"]
        need(not name or name == expected_name, "請使用本輪派工所記的 clone 名稱")
        name = expected_name
    label = runner_label(name) if name else None
    runner_id = recorded_runner_id(load("mac.json")) if (STATE / "runner.json").exists() else None
    close_runs = pending_runs()
    need(not close_runs, f"仍有未完試跑 run {sorted(close_runs)}，先確認本輪取消已生效")
    active = [item for item in runners() if item["name"] == name or item["id"] == runner_id
              or pilot_runner(item)]
    need(len(active) <= 1, "發現多台試跑 runner，請保留 ID 查清")
    for item in active:
        need(item["name"] == name and labels(item) == [label]
             and (runner_id is None or item["id"] == runner_id),
             "試跑 runner 與本輪登記不符，請保留 ID 查清")
        print(f"尚有登記 ID {item['id']}，狀態 {item['status']}。請記下 ID 並等 GitHub 自動清理。")
        need(item["status"] == "offline" and not item["busy"], "runner 還能接單或仍有工作")
    exclude_id = active[0]["id"] if len(active) == 1 else None
    unchanged = snapshot(exclude_id=exclude_id) == state["before"]
    print("現役 CI 路由、fork 設定及原 runner 登記與試跑前一致。" if unchanged else
          "現役 CI 讀回有差異，請保留證據查明。")
    if not active:
        print("試跑 runner ID／名稱與標籤已離開 runner 清單。")
    need(unchanged, "試跑前後快照不一致")
    return 3 if active else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "hosted", "baseline", "pre-register", "confirm-runner",
                                         "mac", "recover", "receipt", "close"))
    parser.add_argument("value", nargs="?")
    parser.add_argument("run_id", nargs="?", type=int)
    args = parser.parse_args()
    try:
        need(platform.system() == "Darwin" and platform.machine() == "arm64",
             "請在新 Mac 的一般使用者終端機執行")
        if args.step == "prepare":
            prepare(args.value or "")
            return 0
        state = load("before.json")
        if args.step == "hosted":
            need(snapshot() == state["before"], "試跑前快照已漂移")
            dispatch(state, "hosted", {})
        elif args.step == "baseline":
            valid_baseline(state)
        elif args.step == "pre-register":
            check_tag(state)
            pre_register(state)
        elif args.step == "confirm-runner":
            check_tag(state)
            confirm_runner(state, args.value or "")
        elif args.step == "mac":
            valid_baseline(state)
            mac_dispatch(state, args.value or "")
        elif args.step == "recover":
            recover(state, args.value, args.run_id or 0)
        elif args.step == "receipt":
            check_tag(state)
            mac = load("mac.json")
            hosted = load("hosted.json")
            try:
                runner_id = recorded_runner_id(mac)
            except FileNotFoundError:
                runner_id = None
            data = compare(api_get, state["sha"], state["tree"], state["tag"],
                           hosted["runId"], mac["runId"], mac["runnerName"], runner_id,
                           hosted_request=hosted["requestId"], mac_request=mac["requestId"])
            print(json.dumps(data, indent=2, ensure_ascii=False))
            return 0 if data["verified"] else 1
        else:
            return closeread(state, args.value or "")
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(str(error) if isinstance(error, ReceiptError) else
              "試跑工具無法完成這一步。保留現有資料，勿重送派工。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
