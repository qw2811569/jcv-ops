"""Read only the per-episode Podcast deliverables. Run in prod-watch's scan worker.

#15–#18 由 MacBook Pro 的 LaunchAgent local.jcv.auto-transcript 每 30 分鐘執行
~/jcv-jobs/transcripts/auto.sh，輪詢 Firstory RSS，用 mlx_whisper 轉錄，
再經 rsync／ssh 寫進 mac-mini 正式根並產生衍生檔。晚間上架後還要等輪詢、
轉錄和傳輸，期限留到隔天 12:00。MacBook 關機或睡眠時 #15–#18 會停產。
mac-mini 沒有這條排程，mac-mini 版 auto-transcript 尚未上線
（runtime/jcv-ops/macmini/jobs/INVENTORY.md 第 9 行）。
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple, Union

TAIPEI = timezone(timedelta(hours=8))
FUTURE_SKEW = timedelta(minutes=5)
MIN_JPEG_BYTES = 10 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
PENDING = "pending_definition"
LATE_START = "{ep}/editorial-intake.late-start.json"
SCRIPT = "broadcast-script.md"
CHECKED_DRAFT = "checked_draft"
SCRIPT_SHA = "script_sha256"
CHECKED_AT = "checked_at"
CARDS = "card-data.json"
MISSED = "MISSED_ISSUANCE"
SETTLED = ("CLOSED_POSITIONS", "CLOSED_CASH", "VOID_CALENDAR", "VOID_SOURCE", MISSED)
RECEIVED = "data/drive-received/{ep}/"
DEFAULT_FEED_ROOT = "~/.local/state/jcv-podcast/drive-feed"
EVENING = "0 18:30"
NIGHT = "0 21:00"
NEXT_NOON = "1 12:00"
FEED_STATUS_RE = re.compile(r"^[A-Z0-9_]{1,40}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
EP_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])ep([1-9][0-9]*)(?![0-9])", re.I)
SRT_TIME_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{3}")
SHARED_OR_OWN_IDENTITY = frozenset({6, 11, 14, 19, 20})


class Item(NamedTuple):
    name: str
    slot: str
    due: Union[str, timedelta]
    paths: tuple
    timestamp: str = ""
    final_due: str = ""


# Day offsets are relative to the registry air_date, in Taipei.
ITEMS = {
    1: Item("選題候選池", "*", "-1 21:00", ("{ep}/editorial-intake.preclose.json", LATE_START), "captured_at"),
    2: Item("盤後補料", "*", EVENING, ("{ep}/editorial-intake.postclose-delta.json", LATE_START), "built_at"),
    3: Item("研究重點整理", "*", EVENING, ("{ep}/cowork/brief.research.json",)),
    4: Item("行情包", "wed", EVENING, ("{ep}/market-pack.json", "{ep}/recording-market-pack.json"), "fetched_at"),
    5: Item("族群榜", "wed", EVENING, ("{ep}/sector-board.json",), "window.fetched_at"),
    6: Item("產業地圖進度", "wed", EVENING, ("data/industry-map-series-state.json",)),
    7: Item("每週對帳單", "wed", "-1 21:00", ("{ep}/每週對帳單/*.jpg",)),
    8: Item("全市場族群掃描", "fri", NIGHT, ("{ep}/biaotai-raw-scan.json",), "metadata.generated_at_asia_taipei"),
    9: Item("族群表態預覽", "fri", "0 18:35", ("{ep}/biaotai-preview/preview-complete.json",)),
    # Writer-picked list is issued after the 21:10 cutoff; retries run until 21:45 with a 50m outer cap.
    10: Item("自動選股名單", "fri", "0 22:05", ("{ep}/research-mainline-shadow-issuance.json",), "issued_at", "0 22:05"),
    # The Friday lane settles the list of the previous Friday and writes in that episode's folder.
    11: Item("開獎自動入帳", "fri", "0 19:15", ("{previous}/research-mainline-shadow-settlement.json",), "settled_at"),
    12: Item("收回稿子", "*", NIGHT, (RECEIVED + "r*/" + SCRIPT,), "at"),
    # The cards receipt is rewritten every poll. Use the verified file's mtime.
    13: Item("收回圖卡", "*", NIGHT, (RECEIVED + "cards/r*/" + CARDS,)),
    14: Item("錄音前檢查", "*", timedelta(minutes=15), ("data/recording-preflight/{ep}/latest.json",), CHECKED_AT),
    15: Item("逐字稿", "*", NEXT_NOON, ("{ep}/{ep}-逐字稿.md",)),
    16: Item("字幕", "*", NEXT_NOON, ("{ep}/published-asr.srt",)),
    17: Item("短影音候選", "*", NEXT_NOON, ("{ep}/shorts-candidates.json",)),
    18: Item("聽寫錯字庫", "*", NEXT_NOON, ("data/voice-lexicon-candidates/{ep}.json",)),
    19: Item("放料", "*", "0 17:00", ("state/{air}-{feed_slot}.json",)),
    # Friday pack 2 starts at 18:40 with 300+ research-brief files and takes ~42m to finish uploading.
    20: Item("放料第二包", "fri", "0 19:45", ("state/{air}-fri-2.json",)),
}
DEFAULT_DEADLINES = {str(i): ITEMS[i].due for i in (10, 11, 13, 19, 20)}
DEFAULT_DEADLINES["10_final"] = ITEMS[10].final_due
DEFAULT_DEADLINES["19_wed"] = ITEMS[19].due
DEFAULT_DEADLINES["19_fri"] = ITEMS[19].due

# Thresholds set below 30% of the historical EP60-EP83 minimums to block empty shells only.
ROW_RULES = {
    1: ("candidate_union", 10, ("stock_id", "name")),
    3: ("required_inputs", 10, ("path", "sha256")),
    4: ("rows", 2, ("date", "market", "index_close")),
    5: ("rows", 100, ("security", "measures")),
    8: ("evidence", 100, ("stock_id", "metrics")),
    17: ("candidates", 1, ("from_cue", "hook_text")),
}
TEXT_MIN_CHARS = {12: 1000, 15: 2000, 16: 1000}


def _directory(root, relative):
    """Never follow a symlink, including at an intermediate path component."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _names(root, directory):
    fd = _directory(root, directory)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def _read(root, path):
    directory = _directory(root, path.parent)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE_BYTES:
            raise ValueError("非一般檔、空檔或過大")
        raw = stream.read(info.st_size)
        after = os.fstat(fd)
        if len(raw) != info.st_size or after.st_mtime_ns != info.st_mtime_ns or after.st_size != len(raw):
            raise ValueError("讀取期間檔案異動")
    return raw, datetime.fromtimestamp(info.st_mtime, TAIPEI)


def _reject_constant(_):
    raise ValueError("JSON 數值無效")


def _json(raw):
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("JSON 無法解析") from None
    if not isinstance(doc, (dict, list)) or not doc:
        raise ValueError("JSON 空白或型別錯誤")
    return doc


def _has_value(value):
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return bool(value)
    return False


def _matches(value, number):
    return str(value).lower() in (str(number), f"ep{number}")


def _identity(doc, number):
    for key in ("episode", "episode_number", "ep"):
        if key in doc and not _matches(doc[key], number):
            raise ValueError("集號不符")


def _time(doc, field, fallback, default_tz=TAIPEI):
    if field:
        value = doc
        for key in field.split("."):
            if not isinstance(value, dict) or key not in value:
                break
            value = value[key]
        else:
            if not isinstance(value, str) or len(value) < 16:
                raise ValueError("時間欄位無效")
            try:
                value = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), value)
                value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value)
                stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=default_tz)
                return stamp.astimezone(TAIPEI), "content"
            except (ValueError, OverflowError):
                raise ValueError("時間欄位無效") from None
    return fallback, "mtime"


def _check_not_future(stamp, source, now):
    if source == "content" and now is not None and stamp - now > FUTURE_SKEW:
        raise ValueError("內容寫的時間在未來，不能當證據")


def _iter_received(root, pattern, number, latest):
    # drive-receive leaves incomplete attempts in place. Only a complete
    # revision supersedes an earlier receipt (r10 comes after r9).
    folder = pattern.parent.parent
    revisions = sorted((int(name[1:]) for name in _names(root, folder)
                        if re.fullmatch(r"r(0|[1-9][0-9]*)", name)), reverse=latest)
    last_error = None
    found = False
    for revision in revisions:
        parent = folder / f"r{revision}"
        try:
            raw, _ = _read(root, parent / "receipt.json")
            receipt = _json(raw)
            if not isinstance(receipt, dict):
                raise ValueError("收件記錄格式錯誤")
            if receipt.get("complete") is False:
                continue
            if receipt.get("complete") is not True:
                raise ValueError("缺完整收件標記")
            _identity(receipt, number)
            if type(receipt.get("revision")) is not int or receipt["revision"] != revision:
                raise ValueError("收件版號不符")
        except FileNotFoundError:
            continue
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            if latest:
                raise
            last_error = exc
            continue
        found = True
        yield parent / pattern.name, receipt, hashlib.sha256(raw).hexdigest()
    if not found:
        raise last_error if last_error is not None else ValueError("尚無完整收件記錄")


def _day(value):
    if not isinstance(value, str) or not re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _holiday_postclose(doc, delta, air):
    rechecks = doc.get("required_rechecks")
    if air is None or not isinstance(rechecks, list):
        return False, False
    prefix = f"{air} 上市與上櫃"
    notes = [note for note in rechecks
             if isinstance(note, str) and note.startswith(prefix) and "休市；行情截至 " in note]
    if not notes:
        return False, False
    before, after = _day(delta.get("before_as_of")), _day(delta.get("after_as_of"))
    sessions = delta.get("new_sessions")
    ok = (isinstance(sessions, list) and not sessions
          and _day(doc.get("air_date")) == air
          and before is not None and before == after and after < air
          and any(f"休市；行情截至 {after}，" in note for note in notes))
    return True, ok


def _validate_md_text(text, index, number):
    lines = text.lstrip("\ufeff").splitlines()
    for line in lines:
        if line.strip():
            found = EP_TOKEN_RE.findall(line)
            if found and str(number) not in found:
                raise ValueError(f"寫的是 EP{found[0]}")
            break
    min_chars = TEXT_MIN_CHARS[index]
    body_chars = sum(
        len(re.sub(r"\s+", "", line))
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    )
    if body_chars < min_chars:
        label = "稿件" if index == 12 else "逐字稿"
        raise ValueError(f"{label}正文不足 {min_chars} 字")


def _validate_srt_text(text):
    body_chars = 0
    for line in text.lstrip("\ufeff").splitlines():
        stripped = line.strip()
        if not stripped or re.fullmatch(r"\d+", stripped) or SRT_TIME_RE.match(stripped):
            continue
        body_chars += len(re.sub(r"\s+", "", stripped))
    min_chars = TEXT_MIN_CHARS[16]
    if body_chars < min_chars:
        raise ValueError(f"字幕正文不足 {min_chars} 字")


def _validate_preview_files(root, doc, number):
    ep_dir = f"ep{number}"
    for key in ("json", "md"):
        entry = doc.get(key)
        if not isinstance(entry, dict):
            raise ValueError("缺預覽完成記錄")
        rel = entry.get("path")
        expected_bytes = entry.get("bytes")
        expected_sha = entry.get("sha256")
        if (not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel
                or rel.startswith("/") or type(expected_bytes) is not int or expected_bytes <= 0
                or not isinstance(expected_sha, str) or not SHA256_HEX_RE.fullmatch(expected_sha)):
            raise ValueError("缺預覽完成記錄")
        parts = rel.split("/")
        if len(parts) < 2 or any(part in ("", ".", "..") for part in parts) or parts[0] != ep_dir:
            raise ValueError(f"預覽檔路徑超出 {ep_dir}（{key}）")
        try:
            raw, _ = _read(root, Path(rel))
        except FileNotFoundError:
            raise ValueError(f"預覽檔不見（{key}）") from None
        except ValueError:
            raise ValueError(f"預覽檔無效（{key}）") from None
        if len(raw) != expected_bytes or hashlib.sha256(raw).hexdigest() != expected_sha.lower():
            raise ValueError(f"預覽檔大小或 SHA 不符（{key}）")


def _validate(doc, index, number, draft, late_start, air=None):
    data_index = 1 if late_start else index
    if data_index in ROW_RULES:
        key, minimum, required = ROW_RULES[data_index]
        rows = doc.get(key)
        if not isinstance(rows, list):
            raise ValueError(f"缺少有效資料 {key}")
        valid = [row for row in rows
                 if isinstance(row, dict) and all(_has_value(row.get(field)) for field in required)]
        if len(valid) < minimum:
            raise ValueError(f"缺少有效資料 {key}（至少 {minimum} 列）")
    if data_index == 2:
        delta = doc.get("market_delta")
        rows = delta.get("rows") if isinstance(delta, dict) else None
        if not isinstance(rows, list):
            raise ValueError("缺盤後行情 market_delta.rows")
        if rows:
            valid = [row for row in rows
                     if isinstance(row, dict) and row.get("date") and row.get("market") and row.get("index_close")]
            if not valid:
                raise ValueError("缺盤後行情 market_delta.rows")
            if not any(air is not None and _day(row.get("date")) == air for row in valid):
                raise ValueError("盤後行情不是播出日的")
        else:
            claimed, ok = _holiday_postclose(doc, delta, air)
            if not ok:
                raise ValueError("休市日行情沒有到最後交易日" if claimed else "缺盤後行情 market_delta.rows")
    if index == 3:
        task = doc.get("task")
        if not isinstance(task, dict) or not task.get("goal") or not task.get("required_sections"):
            raise ValueError("缺研究任務內容")
    if index == 11:
        if not str(doc.get("contract_version", "")).startswith("research-mainline-shadow-settlement-"):
            raise ValueError("不是結算記錄")
        if not doc.get("episode") or doc.get("status") not in SETTLED or not doc.get("settled_at"):
            raise ValueError("缺結算結果")
    if index == 9:
        for key in ("json", "md"):
            entry = doc.get(key)
            if not isinstance(entry, dict) or not entry.get("sha256") or not entry.get("bytes"):
                raise ValueError("缺預覽完成記錄")
    if index == 13:
        if not any(isinstance(v, (dict, list)) and bool(v) for v in doc.values()):
            raise ValueError("圖卡資料是空的")
    if index == 18:
        rows = doc.get("candidates")
        if not isinstance(rows, list) or not rows or not all(
                isinstance(row, dict) and _has_value(row.get("word")) for row in rows):
            raise ValueError("缺少有效資料 candidates")
    if index == 6:
        rows = doc.get("episodes")
        if not isinstance(rows, list) or not any(isinstance(row, dict) and _matches(row.get("episode"), number)
                                                 for row in rows):
            raise ValueError("進度表缺本集")
    else:
        _identity(doc, number)
    if index == 8 and isinstance(doc.get("metadata"), dict):
        _identity(doc["metadata"], number)
    if index == 10:
        calls = doc.get("calls")
        if not isinstance(calls, list) or not calls:
            raise ValueError("缺選股或空手紀錄")
        for call in calls:
            if not isinstance(call, dict):
                raise ValueError("缺選股或空手紀錄")
            kind = call.get("kind")
            if kind == "STOCK":
                if not _has_value(call.get("stock_id")):
                    raise ValueError("STOCK 缺少股票代號")
            elif kind == "CASH":
                if not _has_value(call.get("reason")):
                    raise ValueError("CASH 缺少 reason")
            else:
                raise ValueError("缺選股或空手紀錄")
    if index == 14:
        if not draft["produced_at"]:
            raise ValueError("缺最新完整稿，無法核對 SHA")
        checked = doc.get(CHECKED_DRAFT)
        if not isinstance(checked, dict) or not checked.get(SCRIPT_SHA):
            raise ValueError("缺版本紀錄，預檢沒記錄檢查的是哪一版稿（缺 SHA）")
        if not _matches(checked.get("episode"), number):
            raise ValueError("預檢集號不符")
        revision = checked.get("revision")
        if isinstance(revision, str) and re.fullmatch(r"r(0|[1-9][0-9]*)", revision):
            revision = int(revision[1:])
        if type(revision) is not int or revision < 0:
            raise ValueError("checked_draft.revision 欄位格式不對，應為 rK 或非負整數 K")
        if revision != draft["revision"]:
            raise ValueError("未檢查最新 rK 稿件")
        if checked[SCRIPT_SHA] != draft["sha256"]:
            raise ValueError("稿件 SHA 與最新稿不符")
        stamp = checked.get(CHECKED_AT)
        if not isinstance(stamp, str) or not re.search(r"(Z|[+-]\d\d:?\d\d)$", stamp):
            raise ValueError("缺含時區的預檢時間")


def _inspect_single(root, path, index, number, draft, air, now, receipt, receipt_sha, prior_shas):
    raw, modified = _read(root, path)
    digest = hashlib.sha256(raw).hexdigest()
    if prior_shas and digest in prior_shas:
        raise ValueError(f"跟 EP{prior_shas[digest]} 一模一樣")
    doc = {}
    late_start = path.name == Path(LATE_START).name
    if path.suffix == ".json":
        doc = _json(raw)
        if not isinstance(doc, dict):
            raise ValueError("預期 JSON 物件")
        _validate(doc, index, number, draft, late_start, air)
        if index == 9:
            _validate_preview_files(root, doc, number)
    elif index == 7:
        if len(raw) < MIN_JPEG_BYTES or not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("JPEG 太小或格式錯誤")
    elif index in (12, 15):
        _validate_md_text(raw.decode("utf-8"), index, number)
    elif index == 16:
        _validate_srt_text(raw.decode("utf-8"))
    elif not raw.decode("utf-8").strip():
        raise ValueError("文字空白")
    if receipt:
        files = receipt.get("files")
        if not isinstance(files, list) or not any(
                isinstance(row, dict) and row.get("name") == path.name and row.get("sha256") == digest
                and row.get("bytes") == len(raw) for row in files):
            raise ValueError("收件 SHA 或大小不符")
    field = "captured_at" if late_start else ITEMS[index].timestamp
    if index == 14:
        doc = doc[CHECKED_DRAFT]
    stamp, source = _time(receipt or doc, field, modified)
    _check_not_future(stamp, source, now)
    if index == 2 and late_start:
        cutoff = datetime.fromisoformat(f"{air}T13:30:00+08:00")
        if source != "content" or stamp <= cutoff:
            raise ValueError("late-start 早於播出日 13:30，不算盤後補料")
    if index == 14 and stamp < datetime.fromisoformat(draft["produced_at"]):
        raise ValueError("預檢早於收稿")
    result = dict(path=str(path), bytes=len(raw), sha256=digest, produced_at=stamp.isoformat(), time_source=source)
    if receipt:
        result.update(revision=receipt["revision"], receipt_sha256=receipt_sha)
    if index == 11:
        result["settlement"] = doc["status"]
    return result


def _inspect(root, path, index, number, draft, air=None, latest=False, now=None, prior_shas=None):
    if index not in (12, 13):
        return _inspect_single(root, path, index, number, draft, air, now, None, None, prior_shas)
    last_error = None
    for candidate_path, receipt, receipt_sha in _iter_received(root, path, number, latest):
        try:
            return _inspect_single(root, candidate_path, index, number, draft, air, now,
                                   receipt, receipt_sha, prior_shas)
        except (FileNotFoundError, ValueError, UnicodeDecodeError, OSError) as exc:
            if latest:
                raise
            last_error = exc
    raise last_error if last_error is not None else ValueError("尚無完整收件記錄")


def _safe_status_token(value):
    return value if isinstance(value, str) and FEED_STATUS_RE.fullmatch(value) else None


def _resolve_readback_rel(feed_root, raw_path):
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path or "\\" in raw_path:
        return None
    runs_dir = Path(feed_root) / "runs"
    if raw_path.startswith("~"):
        candidate = os.path.expanduser(raw_path)
    else:
        candidate = raw_path
    if os.path.isabs(candidate):
        matched_rel = None
        for base in (str(runs_dir), os.path.realpath(str(runs_dir))):
            prefix = base.rstrip("/") + "/"
            if candidate.startswith(prefix):
                matched_rel = candidate[len(prefix):]
                break
        if matched_rel is None:
            return None
        rel_str = matched_rel
    else:
        if not candidate.startswith("runs/"):
            return None
        rel_str = candidate[len("runs/"):]
    parts = rel_str.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None
    return Path(*parts)


def _inspect_feed(feed_root, rel_path, number, now):
    raw, modified = _read(feed_root, rel_path)
    digest = hashlib.sha256(raw).hexdigest()
    doc = _json(raw)
    if not isinstance(doc, dict):
        raise ValueError("預期 JSON 物件")
    prep = doc.get("preparation")
    has_ep = isinstance(prep, dict) and _has_value(prep.get("episode"))
    if has_ep and str(prep.get("episode")).lower() != f"ep{number}":
        raise ValueError("放料集號不符")
    status = doc.get("status")
    if status != "DONE":
        token = _safe_status_token(status)
        raise ValueError(f"放料停在 {token}" if token else "放料狀態不是 DONE")
    if not has_ep:
        raise ValueError("放料集號不符")
    upload = doc.get("upload")
    if not isinstance(upload, dict) or not upload:
        raise ValueError("放料缺少上傳記錄")
    up_status = upload.get("status")
    if up_status != "DONE":
        token = _safe_status_token(up_status)
        raise ValueError(f"上傳停在 {token}" if token else "上傳狀態不是 DONE")
    verified = upload.get("verified_files")
    if not isinstance(verified, list) or not verified:
        raise ValueError("送了但沒有讀回核對")

    stamp, source = modified, "mtime"
    rb_rel = _resolve_readback_rel(feed_root, upload.get("readback_path"))
    if rb_rel is not None:
        try:
            rb_raw, _ = _read(Path(feed_root) / "runs", rb_rel)
            rb_doc = _json(rb_raw)
            if isinstance(rb_doc, dict) and rb_doc.get("checked_at"):
                rb_stamp, rb_source = _time(rb_doc, "checked_at", modified, default_tz=timezone.utc)
                _check_not_future(rb_stamp, rb_source, now)
                stamp, source = rb_stamp, rb_source
        except ValueError as exc:
            if "未來" in str(exc):
                raise
        except (OSError, UnicodeDecodeError):
            pass

    return dict(path=str(rel_path), bytes=len(raw), sha256=digest, produced_at=stamp.isoformat(), time_source=source)


def _due(air, rule):
    offset, clock = rule.split()
    return datetime.fromisoformat(f"{air}T{clock}+08:00") + timedelta(days=int(offset))


def _deadline_rule(index, slot, overrides):
    if index == 19:
        if f"19_{slot}" in overrides:
            return overrides[f"19_{slot}"]
        if "19" in overrides:
            return overrides["19"]
        return DEFAULT_DEADLINES["19"]
    if str(index) in DEFAULT_DEADLINES:
        return overrides.get(str(index), DEFAULT_DEADLINES[str(index)])
    return ITEMS[index].due


def _paths(root, index, number, previous=None, air=None, slot=None):
    feed_slot = "wed" if slot == "wed" else "fri-1"
    for template in ITEMS[index].paths:
        path = Path(template.format(ep=f"ep{number}", previous=f"ep{previous}", air=air, feed_slot=feed_slot))
        if index != 7:
            yield path
            continue
        for name in sorted(_names(root, path.parent)):
            label = re.match(r"ep([0-9]+)", name, re.I)
            if name.endswith(".jpg") and not name.startswith(".") and (not label or int(label[1]) == number):
                yield path.parent / name


def _finalize_cell(cell, now, due, rule, reason, saw_oserror, saw_non_oserror):
    if cell["produced_at"]:
        reason = None
    elif saw_oserror and not saw_non_oserror:
        cell["read_error"] = True
    if rule == PENDING:
        cell.update(status="undefined", reason="期限待 t11 確認")
    elif due is None:
        cell.update(status="missing", reason=reason)
    elif now < due:
        cell.update(status="not_due", reason=reason)
    elif reason:
        cell.update(status="missing", reason=reason)
    elif datetime.fromisoformat(cell["produced_at"]) > due:
        cell.update(status="late", reason="產出超過期限")
    else:
        cell.update(status="ok")
    return cell


def _cell_settlement_multi(root, cell, previous_list, due, rule, now):
    failed = []
    latest_ok = None
    all_oserror = True
    for prev_ep in previous_list:
        path = Path(ITEMS[11].paths[0].format(previous=f"ep{prev_ep}"))
        try:
            res = _inspect(root, path, 11, prev_ep, None, None, now=now)
        except FileNotFoundError:
            failed.append((prev_ep, str(path), "找不到檔案"))
            all_oserror = False
        except UnicodeDecodeError:
            failed.append((prev_ep, str(path), "文字非 UTF-8"))
            all_oserror = False
        except ValueError as exc:
            failed.append((prev_ep, str(path), str(exc)))
            all_oserror = False
        except OSError as exc:
            failed.append((prev_ep, str(path), f"檔案打不開，先查權限或外接碟（{type(exc).__name__}）"))
        else:
            if res.get("settlement") == MISSED:
                continue
            if latest_ok is None or res["produced_at"] > latest_ok["produced_at"]:
                latest_ok = res
    if failed:
        cell["path"] = failed[0][1]
        reason = "、".join(f"EP{ep} 尚未結算（{why}）" for ep, _, why in failed)
        return _finalize_cell(cell, now, due, rule, reason, all_oserror, not all_oserror)
    if latest_ok is None:
        cell.update(deadline=None, reason="前一週沒有名單，沒有東西可以結算")
        return cell
    cell.update(latest_ok)
    return _finalize_cell(cell, now, due, rule, None, False, False)


def _cell(root, index, number, slot, air, now, draft, overrides, historical, previous,
          prior_shas=None, feed_root=None):
    item = ITEMS[index]
    prev_list = previous if isinstance(previous, (list, tuple)) else ([previous] if previous else [])
    first_prev = prev_list[0] if prev_list else None
    feed_slot = "wed" if slot == "wed" else "fri-1"
    cell = dict(name=item.name,
                path=item.paths[0].format(ep=f"ep{number}", previous=f"ep{first_prev}", air=air, feed_slot=feed_slot),
                status="not_applicable", bytes=None, sha256=None, produced_at=None, time_source=None,
                deadline=None, reason=None)
    if item.slot not in ("*", slot):
        return cell

    rule = _deadline_rule(index, slot, overrides)
    if index == 14:
        # #12 measures first delivery. #14 must use the highest complete rK.
        if draft["produced_at"]:
            try:
                draft = _inspect(root, next(_paths(root, 12, number)), 12, number, None, air, latest=True, now=now)
            except (OSError, ValueError):
                cell.update(status="missing", reason="最新稿或收件記錄無法核對", check_error=True)
                return cell
            cell["draft_revision"] = draft["revision"]
            cell["draft_sha256"] = draft["sha256"]
        due = (datetime.fromisoformat(draft["produced_at"]) + rule
               if draft["produced_at"] else None)
    else:
        due = None if rule == PENDING else _due(air, rule)
    if index == 10:
        final = overrides.get("10_final", DEFAULT_DEADLINES["10_final"])
        cell["final_deadline"] = None if final == PENDING else _due(air, final).isoformat()
    cell["deadline"] = due.isoformat() if due else None

    if index == 14 and due is None:
        # No script means the 15-minute timer hasn't started. Only #12 can alert.
        cell.update(status="not_due" if draft["status"] == "not_due" else "missing",
                    reason="尚無完整稿，無法核對 SHA 或起算期限")
        return cell

    if index == 11 and len(prev_list) >= 2:
        return _cell_settlement_multi(root, cell, prev_list, due, rule, now)

    reason = "找不到檔案"
    saw_oserror = False
    saw_non_oserror = False
    scan_root = feed_root if index in (19, 20) else root
    try:
        for path in _paths(scan_root, index, number, first_prev, air=air, slot=slot):
            try:
                if index in (19, 20):
                    result = _inspect_feed(scan_root, path, number, now)
                else:
                    result = _inspect(scan_root, path, index, first_prev if index == 11 else number,
                                      draft, air, now=now, prior_shas=prior_shas)
            except FileNotFoundError:
                continue
            except UnicodeDecodeError:
                reason = "文字非 UTF-8"
                saw_non_oserror = True
            except ValueError as exc:
                reason = str(exc)
                saw_non_oserror = True
            except OSError as exc:
                reason = f"檔案打不開，先查權限或外接碟（{type(exc).__name__}）"
                saw_oserror = True
            else:
                if result.get("settlement") == MISSED:
                    # The Saturday lane wrote this record. Friday has nothing to settle, so it proves nothing.
                    cell.update(deadline=None, reason="前一週沒有名單，沒有東西可以結算")
                    return cell
                if not cell["produced_at"] or result["produced_at"] < cell["produced_at"]:
                    cell.update(result)
    except FileNotFoundError:
        pass
    except OSError as exc:
        reason = f"檔案打不開，先查權限或外接碟（{type(exc).__name__}）"
        saw_oserror = True

    if cell["produced_at"]:
        reason = None
    elif saw_oserror and not saw_non_oserror:
        cell["read_error"] = True
    if rule == PENDING:
        cell.update(status="undefined", reason="期限待 t11 確認")
    elif now < due:
        cell.update(status="not_due", reason=reason)
    elif reason:
        cell.update(status="missing", reason=reason)
    elif datetime.fromisoformat(cell["produced_at"]) > due:
        # Pre-monitoring rewrites cannot date the first delivery. Even issued_at
        # can describe a later final list. Retain the file observation for audit.
        if historical and (cell["time_source"] == "mtime" or index == 10):
            cell.update(status="undefined", reason="有檔案，時間無法確認")
        else:
            cell.update(status="late", reason="產出超過期限")
    else:
        cell.update(status="ok")
    return cell


def _parse_holidays(raw):
    """解析設定檔或 registry 內的休市日清單，回傳 date 集合。"""
    days = set()
    if isinstance(raw, dict):
        items = []
        for k, v in raw.items():
            if k in ("dates", "holidays") and isinstance(v, (list, tuple, set)):
                items.extend(v)
            else:
                items.append(k)
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return days
    for entry in items:
        d = _day(entry)
        if d is not None:
            days.add(d)
    return days


def build_grid(root, now, deadlines=None, baseline=82, feed_root=None, holidays=None):
    now = now.astimezone(TAIPEI)
    overrides = dict(deadlines or {})
    resolved_feed_root = Path(os.path.expanduser(str(feed_root))) if feed_root is not None else Path(
        os.path.expanduser(DEFAULT_FEED_ROOT)
    )
    try:
        registry = _json(_read(root, Path("episode-registry.json"))[0])
    except ValueError:
        raise ValueError("registry 格式錯誤") from None
    entries = registry.get("episodes") if isinstance(registry, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ValueError("registry 缺 episodes")
    holiday_dates = _parse_holidays(holidays)
    for h_key in ("holidays", "market_holidays", "closed_dates"):
        holiday_dates.update(_parse_holidays(registry.get(h_key)))
    episodes = {}
    errors = {}
    fridays = {}
    registered_dates = set()
    candidates = []
    seen_valid_episode = False
    for key, entry in entries.items():
        if not re.fullmatch(r"ep[1-9][0-9]*", key):
            errors["registry-key"] = "registry 集號格式錯誤"
            continue
        number = int(key[2:])
        if isinstance(entry, dict):
            reg_air = _day(entry.get("air_date"))
            if reg_air is not None:
                registered_dates.add(reg_air)
            if entry.get("slot_type") == "fri" and entry.get("status") != "cancelled" and reg_air is not None:
                fridays.setdefault(str(reg_air), []).append(number)
        if number < 77:
            continue
        try:
            if not isinstance(entry, dict):
                raise ValueError
            _identity(entry, number)
            if entry.get("status") == "cancelled":
                seen_valid_episode = True
                continue
            air = date.fromisoformat(entry["air_date"])
            if air > now.date() + timedelta(days=1):
                seen_valid_episode = True
                continue
            slot = entry["slot_type"]
            if slot not in ("wed", "fri"):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            errors["registry:" + key] = f"{key.upper()} registry 集數資料無效"
            continue
        candidates.append((number, key, air, slot))
    for day in fridays:
        fridays[day].sort()
    prior_shas = {}
    for number, key, air, slot in sorted(candidates, key=lambda item: item[0]):
        cells = {}
        prev_day = max((day for day in fridays if day < str(air)), default=None)
        previous_list = fridays.get(prev_day, []) if prev_day else []
        for index in ITEMS:
            item_prior = None if index in SHARED_OR_OWN_IDENTITY else prior_shas.get(index)
            cells[str(index)] = _cell(
                root, index, number, slot, air, now, cells.get("12"), overrides,
                number <= baseline, previous_list, prior_shas=item_prior, feed_root=resolved_feed_root,
            )
        for index in ITEMS:
            if index in SHARED_OR_OWN_IDENTITY:
                continue
            sha = cells[str(index)].get("sha256")
            if sha:
                prior_shas.setdefault(index, {}).setdefault(sha, number)
        episodes[key] = dict(air_date=str(air), slot_type=slot, cells=cells)
    if not episodes and not seen_valid_episode:
        raise ValueError("registry 缺 EP77 起應檢集數")
    grid = dict(schema="jcv.podcast-grid/v1", checked_at=now.isoformat(), episodes=episodes)
    if now.weekday() in (2, 4) and now.hour >= 12 and now.date() not in registered_dates and now.date() not in holiday_dates:
        grid["unregistered_today"] = str(now.date())
    for key, row in episodes.items():
        if row["cells"]["14"].get("check_error"):
            errors["receipt:" + key] = f"{key.upper()} 錄音前檢查無法核對 data/drive-received/{key}/r*/receipt.json 或稿件，期限無法起算"
    if errors:
        grid["errors"] = errors
    return grid
