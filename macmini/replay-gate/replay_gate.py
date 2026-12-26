#!/usr/bin/env python3
"""Read-only install gate checking Podcast replay receipts before deployment."""
import sys

sys.dont_write_bytecode = True

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import stat
import subprocess

SCHEMA = "jcv.podcast-replay/v1"
REQUIRED_EPISODES = ("EP82", "EP83", "EP84")
GIT_TIMEOUT_SECONDS = 30
FUTURE_SKEW_SECONDS = 600
MAX_RECEIPT_BYTES = 10 * 1024 * 1024
MAX_MANIFEST_BYTES = 10 * 1024 * 1024
MAX_PLIST_BYTES = 2 * 1024 * 1024
MAX_INPUTS_BYTES = 1 * 1024 * 1024

DEFAULT_RECEIPTS = "/Volumes/JCV-Projects/tools/replay-receipts"
DEFAULT_REPO = "/Volumes/JCV-Projects/app/jcv-podcast"
DEFAULT_FORMAL_ROOT = "/Volumes/JCV-Projects/runtime/jcv-podcast"
DEFAULT_FEED_PLIST = "~/Library/LaunchAgents/jcv-podcast-drive-feed.plist"

DEFAULTS = (
    ("--receipts", "receipts", DEFAULT_RECEIPTS),
    ("--repo", "repo", DEFAULT_REPO),
    ("--formal-root", "formal_root", DEFAULT_FORMAL_ROOT),
    ("--feed-plist", "feed_plist", DEFAULT_FEED_PLIST),
)

SHA40_RE = re.compile(r"[0-9a-f]{40}")
SHA64_RE = re.compile(r"[0-9a-f]{64}")
ISO_TS_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|([+-])(\d{2}):([0-5]\d))"
)
DOC_ONLY_TOP_FILES = frozenset({b"README.md", b"AGENTS.md", b"CLAUDE.md", b"INDEX.md"})
DOC_ONLY_PREFIXES = (b"docs/", b".github/")


class GateStop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class _StrictParser(argparse.ArgumentParser):
    def error(self, message):
        raise GateStop("INVALID_ARGS", "參數錯誤（{}），請檢查呼叫指令後重試。".format(_sanitize(message)))


def _sanitize(text):
    return str(text).replace("\r", " ").replace("\n", " ").strip()


def _format_overrides(overrides):
    if not overrides:
        return ""
    return " overrides=" + ",".join(overrides)


def _read_regular_file(path, missing_code, missing_msg, not_file_code, not_file_msg, max_bytes, nofollow=False):
    try:
        linfo = os.lstat(path)
    except FileNotFoundError:
        raise GateStop(missing_code, missing_msg)
    except OSError:
        raise GateStop(not_file_code, not_file_msg)

    if nofollow and stat.S_ISLNK(linfo.st_mode):
        raise GateStop("RECEIPT_IS_SYMLINK", "收據不可為符號連結，請找 t11 重新產生正式收據。")
    if nofollow and not stat.S_ISREG(linfo.st_mode):
        raise GateStop(not_file_code, not_file_msg)

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | (getattr(os, "O_NOFOLLOW", 0) if nofollow else 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise GateStop(missing_code, missing_msg)
    except OSError:
        raise GateStop(not_file_code, not_file_msg)

    try:
        finfo = os.fstat(fd)
        if not stat.S_ISREG(finfo.st_mode):
            raise GateStop(not_file_code, not_file_msg)
        if finfo.st_size > max_bytes:
            raise GateStop("FILE_TOO_LARGE", "檔案超過允許大小，請找 t8 或 t11 檢查。")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(data) > max_bytes:
        raise GateStop("FILE_TOO_LARGE", "檔案超過允許大小，請找 t8 或 t11 檢查。")
    return data


def _run_git(repo_path, args):
    if not repo_path.is_dir():
        raise GateStop("REPO_NOT_FOUND", "找不到程式庫資料夾，請找 t8 檢查 --repo 路徑。")
    resolved_repo = repo_path.resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    env["GIT_CEILING_DIRECTORIES"] = str(resolved_repo.parent)
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    cmd = ["git", "--no-replace-objects", "-C", str(repo_path)] + list(args)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
    except OSError:
        raise GateStop("GIT_FAILED", "無法執行 git 指令，請找 t8 檢查環境。")

    try:
        stdout, stderr = proc.communicate(timeout=GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except BaseException:
            try:
                proc.kill()
            except OSError:
                pass
        raise GateStop("GIT_TIMEOUT", "git 指令超過 30 秒未回應，請找 t8 檢查環境與儲存庫。")
    return proc.returncode, stdout, stderr


def _check_commits(repo_path, baseline, release):
    if not SHA40_RE.fullmatch(baseline) or not SHA40_RE.fullmatch(release):
        raise GateStop("INVALID_SHA", "baseline 與 release 都必須是 40 碼小寫 16 進位版本號，請檢查參數。")
    if baseline == release:
        raise GateStop("SAME_SHA", "baseline 與 release 不可相同，請確認要安裝的新版本。")

    rc, out, _ = _run_git(repo_path, ["rev-parse", "--git-dir"])
    if rc != 0 or not out.strip():
        raise GateStop("NOT_A_GIT_REPO", "--repo 不是有效的 git 儲存庫，請找 t8 檢查路徑。")

    for label, sha in (("baseline", baseline), ("release", release)):
        rc, out, _ = _run_git(repo_path, ["cat-file", "-t", sha])
        if rc != 0 or out.strip() != b"commit":
            raise GateStop(
                "COMMIT_NOT_FOUND",
                "{} 版本在程式庫裡不是有效的 commit，請先確認版本或找 t8。".format(label),
            )


def _check_live_baseline(target, repo_path, baseline, formal_root, feed_plist):
    if target == "formal-root":
        root_path = Path(formal_root)
        if not root_path.is_dir():
            raise GateStop("FORMAL_ROOT_NOT_FOUND", "找不到正式根資料夾，請找 t8 檢查 --formal-root 路徑。")
        manifest_path = root_path / "deploy" / "vm-runtime-manifest.json"
        live_bytes = _read_regular_file(
            manifest_path,
            "LIVE_MANIFEST_MISSING",
            "正式根缺少 deploy/vm-runtime-manifest.json，無法核對現行版本，請找 t8。",
            "LIVE_MANIFEST_INVALID",
            "正式根的 deploy/vm-runtime-manifest.json 無法讀取或不是一般檔案，請找 t8。",
            MAX_MANIFEST_BYTES,
            nofollow=False,
        )
        rc, expected_bytes, _ = _run_git(repo_path, ["show", "{}:deploy/vm-runtime-manifest.json".format(baseline)])
        if rc != 0:
            raise GateStop("BASELINE_MANIFEST_MISSING", "baseline 版本找不到 deploy/vm-runtime-manifest.json，請找 t8。")
        if live_bytes != expected_bytes:
            raise GateStop(
                "BASELINE_MISMATCH",
                "正式根目前的 deploy/vm-runtime-manifest.json 與 baseline 不一致，請重確認現行版或重跑重播。",
            )
    else:
        plist_path = Path(os.path.expanduser(feed_plist))
        raw_plist = _read_regular_file(
            plist_path,
            "FEED_PLIST_MISSING",
            "找不到 drive-feed 設定檔，請找 t8 檢查 --feed-plist 路徑。",
            "FEED_PLIST_INVALID",
            "drive-feed 設定檔無法讀取或不是一般檔案，請找 t8。",
            MAX_PLIST_BYTES,
            nofollow=False,
        )
        try:
            doc = plistlib.loads(raw_plist)
        except Exception:
            raise GateStop("FEED_PLIST_CORRUPT", "drive-feed 設定檔格式錯誤，無法解析，請找 t8。")
        if not isinstance(doc, dict):
            raise GateStop("FEED_PLIST_CORRUPT", "drive-feed 設定檔格式錯誤，無法解析，請找 t8。")
        prog_args = doc.get("ProgramArguments")
        if not isinstance(prog_args, list) or len(prog_args) < 5 or not isinstance(prog_args[4], str):
            raise GateStop("FEED_PLIST_INVALID", "drive-feed 設定檔缺少 ProgramArguments 第 5 欄，請找 t8。")
        arg4 = prog_args[4]
        if "\x00" in arg4:
            raise GateStop("FEED_PLIST_INVALID", "drive-feed 設定檔的 ProgramArguments 第 5 欄內容異常，請找 t8。")
        trimmed = arg4.rstrip("/")
        if not trimmed:
            raise GateStop("FEED_PLIST_INVALID", "drive-feed 設定檔的 ProgramArguments 第 5 欄內容異常，請找 t8。")
        last_dir = trimmed.rsplit("/", 1)[-1]
        if last_dir != baseline:
            raise GateStop(
                "BASELINE_MISMATCH",
                "drive-feed 目前指向的版本與 baseline 不一致，請確認現行版或請 t11 重跑重播。",
            )


def _is_doc_only_entry(entry):
    if entry in DOC_ONLY_TOP_FILES:
        return True
    for prefix in DOC_ONLY_PREFIXES:
        if entry.startswith(prefix) and len(entry) > len(prefix):
            return True
    return False


def _check_diff_needs_receipt(repo_path, baseline, release):
    rc, out, _ = _run_git(
        repo_path,
        ["diff", "--name-only", "--no-renames", "--ignore-submodules=none", "-z", baseline, release],
    )
    if rc != 0:
        raise GateStop("GIT_DIFF_FAILED", "無法比對 baseline 與 release 的差異，請找 t8 檢查程式庫。")
    if not out:
        raise GateStop("EMPTY_DIFF", "baseline 與 release 之間沒有任何檔案變更，請確認版本並找 t8 或 t11。")
    entries = (out[:-1] if out.endswith(b"\x00") else out).split(b"\x00")
    if not entries or any(not item for item in entries):
        raise GateStop("GIT_DIFF_FAILED", "git diff 輸出格式異常，請找 t8 檢查程式庫。")
    if all(_is_doc_only_entry(item) for item in entries):
        return False, len(entries)
    return True, len(entries)


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise GateStop("RECEIPT_DUPLICATE_KEY", "收據 JSON 含有重複的鍵，請找 t11 重新產生。")
        obj[key] = value
    return obj


def _reject_constant(token):
    raise GateStop("RECEIPT_CORRUPT", "收據 JSON 含有非法數值常數，請找 t11 重新產生。")


def _load_receipt(receipts_dir, target, release):
    receipt_path = Path(receipts_dir) / target / "{}.json".format(release)
    raw = _read_regular_file(
        receipt_path,
        "NO_RECEIPT",
        "找不到這個版本的重播收據，請找 t11 先跑完真檔重播。",
        "RECEIPT_NOT_FILE",
        "收據路徑不是一般檔案或無法讀取，請找 t11 檢查。",
        MAX_RECEIPT_BYTES,
        nofollow=True,
    )
    receipt_sha = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise GateStop("RECEIPT_CORRUPT", "收據不是有效的 UTF-8 文字檔，請找 t11 重新產生。")
    try:
        data = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except GateStop:
        raise
    except (ValueError, TypeError):
        raise GateStop("RECEIPT_CORRUPT", "收據 JSON 損壞無法解析，請找 t11 重新產生。")
    if not isinstance(data, dict):
        raise GateStop("RECEIPT_CORRUPT", "收據最外層必須是 JSON 物件，請找 t11 重新產生。")
    return data, receipt_sha


def _check_header(data, target, release, baseline):
    if data.get("schema") != SCHEMA or not isinstance(data.get("schema"), str):
        raise GateStop("BAD_SCHEMA", "收據 schema 不符，請找 t11 確認收據格式。")
    if data.get("target") != target or not isinstance(data.get("target"), str):
        raise GateStop("TARGET_MISMATCH", "收據 target 與這次要裝的目標不同，請找 t11 重跑對應目標。")
    if data.get("release_sha") != release or not isinstance(data.get("release_sha"), str):
        raise GateStop("RELEASE_MISMATCH", "收據 release_sha 與這次要裝的版本不同，請找 t11 重跑新版。")
    if data.get("baseline_sha") != baseline or not isinstance(data.get("baseline_sha"), str):
        raise GateStop("BASELINE_MISMATCH", "收據 baseline_sha 與正式機現行版不同，代表比錯對象，請找 t11 重跑。")


def _check_inputs_sha(data, receipts_dir):
    receipt_inputs = data.get("inputs_sha256")
    if not isinstance(receipt_inputs, str) or not SHA64_RE.fullmatch(receipt_inputs):
        raise GateStop("BAD_INPUTS_SHA", "收據的 inputs_sha256 不是 64 碼小寫 16 進位，請找 t11 檢查。")
    inputs_file = Path(receipts_dir) / "inputs.sha256"
    raw = _read_regular_file(
        inputs_file,
        "INPUTS_FILE_MISSING",
        "找不到收據目錄的 inputs.sha256，請找 t11 補齊固定真檔雜湊。",
        "INPUTS_FILE_INVALID",
        "inputs.sha256 無法讀取或不是一般檔案，請找 t11 檢查。",
        MAX_INPUTS_BYTES,
        nofollow=False,
    )
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise GateStop("INPUTS_FILE_INVALID", "inputs.sha256 編碼錯誤，請找 t11 檢查。")
    if not lines or not lines[0].split():
        raise GateStop("INPUTS_FILE_INVALID", "inputs.sha256 第一行沒有檢查碼，請找 t11 檢查。")
    expected = lines[0].split()[0]
    if not SHA64_RE.fullmatch(expected):
        raise GateStop("INPUTS_FILE_INVALID", "inputs.sha256 第一行第一欄不是 64 碼小寫檢查碼，請找 t11 檢查。")
    if receipt_inputs != expected:
        raise GateStop("INPUTS_MISMATCH", "收據使用的真檔組與 inputs.sha256 不同，請找 t11 用固定真檔重跑。")


def _check_episodes_and_counts(data):
    episodes = data.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        raise GateStop("BAD_EPISODES", "收據缺少 episodes 清單，請找 t11 檢查。")
    episodes_set = set()
    for ep in episodes:
        if not isinstance(ep, str) or not ep.strip():
            raise GateStop("BAD_EPISODES", "收據 episodes 含有無效集數名稱，請找 t11 檢查。")
        if ep in episodes_set:
            raise GateStop("DUPLICATE_EPISODE", "收據 episodes 有重複集數，請找 t11 重新產生。")
        episodes_set.add(ep)
    if not set(REQUIRED_EPISODES).issubset(episodes_set):
        raise GateStop("MISSING_EPISODE", "收據必須至少包含 EP82、EP83、EP84，請找 t11 補跑。")

    expected = data.get("expected_outputs")
    compared = data.get("compared")
    if not isinstance(expected, dict) or set(expected.keys()) != episodes_set:
        raise GateStop("EXPECTED_KEYS_MISMATCH", "expected_outputs 的集數與 episodes 不一致，請找 t11 檢查。")
    if not isinstance(compared, dict) or set(compared.keys()) != episodes_set:
        raise GateStop("COMPARED_KEYS_MISMATCH", "compared 的集數與 episodes 不一致，請找 t11 檢查。")

    total_compared = 0
    for ep in episodes:
        exp_val = expected[ep]
        cmp_val = compared[ep]
        if type(exp_val) is not int or exp_val <= 0:
            raise GateStop("BAD_EXPECTED_COUNT", "{} 的 expected_outputs 必須是大於 0 的整數，請找 t11 檢查。".format(ep))
        if type(cmp_val) is not int or cmp_val < exp_val:
            raise GateStop("COMPARED_TOO_LOW", "{} 的 compared 少於 expected_outputs，請找 t11 重跑完整比對。".format(ep))
        total_compared += cmp_val
    return len(episodes), total_compared, episodes_set


def _check_differences(data, episodes_set):
    diffs = data.get("differences")
    if not isinstance(diffs, list):
        raise GateStop("BAD_DIFFERENCES", "收據 differences 必須是清單，請找 t11 檢查。")
    seen = set()
    required_keys = ("episode", "file", "old_sha256", "new_sha256", "reason")
    for item in diffs:
        if not isinstance(item, dict):
            raise GateStop("BAD_DIFFERENCE_ITEM", "收據 differences 項目格式錯誤，請找 t11 檢查。")
        for key in required_keys:
            if key not in item:
                raise GateStop("BAD_DIFFERENCE_ITEM", "收據 differences 項目缺少必要欄位，請找 t11 檢查。")
        ep = item["episode"]
        file_name = item["file"]
        old_sha = item["old_sha256"]
        new_sha = item["new_sha256"]
        reason = item["reason"]

        if not isinstance(ep, str) or ep not in episodes_set:
            raise GateStop("BAD_DIFFERENCE_EPISODE", "differences 裡有不在 episodes 清單內的集數，請找 t11 檢查。")
        if not isinstance(file_name, str) or not file_name.strip():
            raise GateStop("BAD_DIFFERENCE_FILE", "differences 裡的 file 不可為空，請找 t11 檢查。")
        if old_sha is not None and (not isinstance(old_sha, str) or not SHA64_RE.fullmatch(old_sha)):
            raise GateStop("BAD_DIFFERENCE_HASH", "differences 的 old_sha256 必須是 64 碼小寫檢查碼或 null，請找 t11 檢查。")
        if new_sha is not None and (not isinstance(new_sha, str) or not SHA64_RE.fullmatch(new_sha)):
            raise GateStop("BAD_DIFFERENCE_HASH", "differences 的 new_sha256 必須是 64 碼小寫檢查碼或 null，請找 t11 檢查。")
        if old_sha is None and new_sha is None:
            raise GateStop("BAD_DIFFERENCE_HASH", "differences 的新舊檢查碼不可同時為 null，請找 t11 檢查。")
        if old_sha == new_sha:
            raise GateStop("BAD_DIFFERENCE_HASH", "differences 的新舊檢查碼不可相同，請找 t11 檢查。")
        if not isinstance(reason, str) or not reason.strip():
            raise GateStop("MISSING_DIFF_REASON", "differences 有一筆沒有填寫理由，請找 t11 補齊理由。")
        pair = (ep, file_name)
        if pair in seen:
            raise GateStop("DUPLICATE_DIFFERENCE", "differences 中同一集同一個檔案出現超過一次，請找 t11 檢查。")
        seen.add(pair)
    return len(diffs)


def _check_expectations(data, episodes_set):
    expectations = data.get("expectations")
    if not isinstance(expectations, list):
        raise GateStop("BAD_EXPECTATIONS", "收據 expectations 必須是清單，請找 t11 檢查。")
    seen = set()
    covered = set()
    required_keys = ("episode", "name", "ok")
    for item in expectations:
        if not isinstance(item, dict):
            raise GateStop("BAD_EXPECTATION_ITEM", "收據 expectations 項目格式錯誤，請找 t11 檢查。")
        for key in required_keys:
            if key not in item:
                raise GateStop("BAD_EXPECTATION_ITEM", "收據 expectations 項目缺少必要欄位，請找 t11 檢查。")
        ep = item["episode"]
        name = item["name"]
        ok = item["ok"]

        if not isinstance(ep, str) or ep not in episodes_set:
            raise GateStop("BAD_EXPECTATION_EPISODE", "expectations 裡有不在 episodes 清單內的集數，請找 t11 檢查。")
        if not isinstance(name, str) or not name.strip():
            raise GateStop("BAD_EXPECTATION_NAME", "expectations 裡的 name 不可為空，請找 t11 檢查。")
        if ok is not True:
            raise GateStop("EXPECTATION_NOT_TRUE", "expectations 有一筆 ok 不是 JSON 的 true，不可以安裝，請找 t11 處理。")
        pair = (ep, name.strip())
        if pair in seen:
            raise GateStop("DUPLICATE_EXPECTATION", "expectations 中同一集同一個 name 出現超過一次，請找 t11 檢查。")
        seen.add(pair)
        covered.add(ep)
    if covered != episodes_set:
        raise GateStop("EXPECTATIONS_MISSING_EPISODE", "expectations 必須每一集至少有一筆，請找 t11 補齊。")
    return len(expectations)


def _check_result_and_time(data):
    result = data.get("result")
    if not isinstance(result, str) or result != "pass":
        raise GateStop("RESULT_NOT_PASS", "收據結果不是 pass，不可以安裝，請找 t11 處理。")

    finished = data.get("finished_at")
    if not isinstance(finished, str):
        raise GateStop("BAD_FINISHED_AT", "收據 finished_at 缺失或格式錯誤，請找 t11 檢查。")
    match = ISO_TS_RE.fullmatch(finished)
    if not match:
        raise GateStop("BAD_FINISHED_AT", "收據 finished_at 必須是含時區的 ISO 時間格式，請找 t11 檢查。")
    date_part, time_part, frac_part, tz_part, _tz_sign, tz_hour_str, tz_min_str = match.groups()
    if tz_part != "Z":
        tz_hour = int(tz_hour_str)
        tz_min = int(tz_min_str)
        if tz_hour > 14 or (tz_hour == 14 and tz_min > 0):
            raise GateStop("BAD_FINISHED_AT", "收據 finished_at 時區偏移不合法，請找 t11 檢查。")
    frac_norm = ""
    if frac_part is not None:
        frac_norm = "." + (frac_part + "000000")[:6]
    tz_norm = "+00:00" if tz_part == "Z" else tz_part
    try:
        dt = datetime.fromisoformat("{}T{}{}{}".format(date_part, time_part, frac_norm, tz_norm))
    except ValueError:
        raise GateStop("BAD_FINISHED_AT", "收據 finished_at 不是合法日期時間，請找 t11 檢查。")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise GateStop("BAD_FINISHED_AT", "收據 finished_at 缺少時區資訊，請找 t11 檢查。")
    now_utc = datetime.now(timezone.utc)
    if dt.astimezone(timezone.utc) > now_utc + timedelta(seconds=FUTURE_SKEW_SECONDS):
        raise GateStop("FINISHED_AT_FUTURE", "收據 finished_at 超過目前時間 10 分鐘以上，請找 t11 或 t8 確認時間。")


def _parse_args(argv):
    parser = _StrictParser(prog="replay_gate.py", add_help=True, allow_abbrev=False)
    parser.add_argument("--target", required=True, choices=("formal-root", "drive-feed"))
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--receipts", default=None)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--formal-root", default=None)
    parser.add_argument("--feed-plist", default=None)
    ns = parser.parse_args(argv)

    overrides = []
    resolved = {}
    for flag, attr, default in DEFAULTS:
        value = getattr(ns, attr)
        if value is None:
            resolved[attr] = default
        else:
            resolved[attr] = value
            if value != default:
                overrides.append(flag)
    return ns.target, ns.baseline, ns.release, resolved, overrides


def run_gate(argv):
    target, baseline, release, paths, overrides = _parse_args(argv)
    override_suffix = _format_overrides(overrides)
    try:
        repo_path = Path(paths["repo"])
        _check_commits(repo_path, baseline, release)
        _check_live_baseline(target, repo_path, baseline, paths["formal_root"], paths["feed_plist"])
        needs_receipt, changed_count = _check_diff_needs_receipt(repo_path, baseline, release)
        if not needs_receipt:
            return (
                0,
                "GATE_NOT_NEEDED target={} 只改文件或 GitHub 設定，{} 檔{}".format(
                    target, changed_count, override_suffix
                ),
            )
        data, receipt_sha = _load_receipt(paths["receipts"], target, release)
        _check_header(data, target, release, baseline)
        _check_inputs_sha(data, paths["receipts"])
        ep_count, total_compared, episodes_set = _check_episodes_and_counts(data)
        diff_count = _check_differences(data, episodes_set)
        exp_count = _check_expectations(data, episodes_set)
        _check_result_and_time(data)
        return (
            0,
            "GATE_OK target={} release={} baseline={} episodes={} compared={} differences={} expectations={} receipt_sha256={}{}".format(
                target,
                release[:12],
                baseline[:12],
                ep_count,
                total_compared,
                diff_count,
                exp_count,
                receipt_sha,
                override_suffix,
            ),
        )
    except GateStop as exc:
        return (
            2,
            "GATE_STOP {} {}{}".format(exc.code, _sanitize(exc.message), override_suffix),
        )


def _emit_line(line):
    out = sys.stdout
    if out is None:
        return False
    try:
        fd = out.fileno()
        os.fstat(fd)
        out.flush()
        payload = (line + "\n").encode("utf-8")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
        return True
    except BaseException:
        return False


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        code, line = run_gate(args)
    except GateStop as exc:
        code = 2
        line = "GATE_STOP {} {}".format(exc.code, _sanitize(exc.message))
    except SystemExit as exc:
        code = 2
        if exc.code in (0, None):
            line = "GATE_STOP HELP 已顯示用法說明，未執行檢查，不可繼續安裝。"
        else:
            line = "GATE_STOP INVALID_ARGS 參數錯誤，請檢查呼叫指令後重試。"
    except BaseException:
        code = 2
        line = "GATE_STOP UNEXPECTED_ERROR 檢查過程發生未預期錯誤，請找 t8 協助排查。"
    if not _emit_line(line):
        os._exit(2)
    return code


if __name__ == "__main__":
    sys.exit(main())
