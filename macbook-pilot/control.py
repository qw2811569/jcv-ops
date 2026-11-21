#!/usr/bin/env python3
"""Run the fixed OPS-39 dispatches from the Mac account signed in to GitHub."""
import argparse
import json
from pathlib import Path
import platform
import re
import subprocess
import sys

from receipt import LABEL, REPO, RUNNER, SHA, WORKFLOW, ReceiptError, api_get, compare, need, read_lane

STATE = Path.home() / ".ops39-control"


def local_git(*args):
    return subprocess.check_output(["git", *args], text=True, stderr=subprocess.DEVNULL).strip()


def api_post(endpoint, body):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "POST",
         "-H", "X-GitHub-Api-Version: 2026-03-10", f"repos/{REPO}/{endpoint}", "--input", "-"],
        input=json.dumps(body), capture_output=True, text=True, timeout=60)
    need(result.returncode == 0, f"GitHub POST 失敗（{endpoint}）。先去 GitHub 確認是否已建立，勿重送。")
    return json.loads(result.stdout)


def write_once(name, data):
    with (STATE / name).open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def load(name):
    return json.loads((STATE / name).read_text(encoding="utf-8"))


def runners():
    return [item for page in api_get("actions/runners?per_page=100", paginate=True)
            for item in page["runners"]]


def labels(runner):
    return sorted(label["name"].lower() for label in runner["labels"])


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
    # The repo variable's value is never copied to the receipt.
    return {
        "checkWorkflowBlob": api_get("contents/.github/workflows/check.yml?ref=main")["sha"],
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
    workflow = api_get(f"actions/workflows/{Path(WORKFLOW).name}")
    need(workflow["path"] == WORKFLOW and workflow["state"] == "active",
         "手動試跑 workflow 尚未在 main 啟用")


def prepare(sha):
    need(re.fullmatch(SHA, sha), "請使用 Assistant 提供的合併後完整 SHA")
    need(local_git("rev-parse", "HEAD") == sha, "本機請先切到該 SHA")
    need(api_get(f"compare/{sha}...main")["status"] in {"ahead", "identical"},
         "指定提交尚未進 main")
    tree = local_git("rev-parse", f"{sha}^{{tree}}")
    local_git("cat-file", "-e", f"{sha}:{WORKFLOW}")
    before = snapshot()
    need(all(LABEL not in item["labels"] for item in before["existingRunners"]),
         "已有試跑標籤的 runner，先查清它的 ID")
    print("有 repo 寫權的帳號：" + ", ".join(before["writeUsers"]))
    answer = input("確認這些人可信、試跑期間已協調暫停派工或改 CI，且免費額度足夠，請輸入 YES：")
    need(answer == "YES", "尚未確認，未建立 tag")
    STATE.mkdir(mode=0o700, exist_ok=False)
    state = {"sha": sha, "tree": tree, "tag": f"ops39-pilot-{sha[:12]}", "before": before}
    write_once("before.json", state)
    api_post("git/refs", {"ref": f"refs/tags/{state['tag']}", "sha": sha})
    check_tag(state)
    print(f"固定 tag 已建立：{state['tag']}。")


def dispatch(state, lane, record):
    check_tag(state)
    guard = f"{lane}-requested.json"
    write_once(guard, record)
    response = api_post(f"actions/workflows/{Path(WORKFLOW).name}/dispatches", {
        "ref": state["tag"],
        "inputs": {"target": lane, "expected_sha": state["sha"], "expected_tree": state["tree"]},
    })
    run_id = response["workflow_run_id"]
    need(type(run_id) is int and run_id > 0, "GitHub 未回有效 run ID，請上網核對，勿重送")
    write_once(f"{lane}.json", {**record, "runId": run_id})
    print(f"{lane} run ID = {run_id}")
    print(f"https://github.com/{REPO}/actions/runs/{run_id}")


def valid_baseline(state):
    check_tag(state)
    hosted = read_lane(api_get, "hosted", load("hosted.json")["runId"],
                       state["sha"], state["tree"], state["tag"])
    print(json.dumps(hosted, ensure_ascii=False))
    need(hosted["verified"], "hosted 結果未證實，保持 Mac runner 停止")


def mac_dispatch(state, name):
    need(re.fullmatch(RUNNER, name), "請貼上當次 clone 的完整名稱")
    eligible = [item for item in runners() if LABEL in labels(item) or item["name"] == name]
    need(len(eligible) == 1, "試跑 runner 必須只有一筆")
    item = eligible[0]
    need(item["name"] == name and labels(item) == [LABEL] and
         item["status"] == "online" and not item["busy"], "試跑 runner 名稱、標籤或狀態不符")
    need(snapshot(exclude_id=item["id"]) == state["before"], "現役 CI 設定或 runner 清單已變動")
    dispatch(state, "mac", {"runnerName": name, "runnerId": item["id"]})


def closeread(state, name):
    need(re.fullmatch(RUNNER, name), "請貼上當次 clone 的完整名稱")
    request = STATE / "mac-requested.json"
    runner_id = load(request.name)["runnerId"] if request.exists() else None
    active = [item for item in runners()
              if item["name"] == name or item["id"] == runner_id or LABEL in labels(item)]
    for item in active:
        need(item["name"] == name and (runner_id is None or runner_id == item["id"])
             and labels(item) == [LABEL], "發現另一台試跑 runner，請保留 ID 查清")
        print(f"尚有登記 ID {item['id']}，狀態 {item['status']}。請記下 ID 並等 GitHub 自動清理。")
        need(item["status"] == "offline" and not item["busy"], "runner 還能接單或仍有工作")
    exclude_id = active[0]["id"] if len(active) == 1 else None
    unchanged = snapshot(exclude_id=exclude_id) == state["before"]
    print("現役 CI 路由、fork 設定及原 runner 登記與試跑前一致。" if unchanged else
          "現役 CI 讀回有差異，請保留證據查明。")
    if not active:
        print("試跑 runner ID／名稱與標籤已離開 runner 清單。")
    need(unchanged, "試跑前後快照不一致")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "hosted", "pre-register", "mac", "receipt", "close"))
    parser.add_argument("value", nargs="?")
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
        elif args.step == "pre-register":
            valid_baseline(state)
            need(snapshot() == state["before"], "試跑前快照已漂移")
            print("可去 GitHub 取短效註冊 token。")
        elif args.step == "mac":
            valid_baseline(state)
            mac_dispatch(state, args.value or "")
        elif args.step == "receipt":
            check_tag(state)
            mac = load("mac.json")
            data = compare(api_get, state["sha"], state["tree"], state["tag"],
                           load("hosted.json")["runId"], mac["runId"], mac["runnerName"], mac["runnerId"])
            print(json.dumps(data, indent=2, ensure_ascii=False))
            return 0 if data["verified"] else 1
        else:
            closeread(state, args.value or "")
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(str(error) if isinstance(error, ReceiptError) else
              "試跑工具無法完成這一步。保留現有資料，勿重送派工。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
