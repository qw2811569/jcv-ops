"""Read only the per-episode Podcast deliverables. Run in prod-watch's scan worker."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple

TAIPEI = timezone(timedelta(hours=8))
MIN_JPEG_BYTES = 10 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
PENDING = "pending_definition"
LATE_START = "{ep}/editorial-intake.late-start.json"
SCRIPT = "broadcast-script.md"
CHECKED_DRAFT = "checked_draft"
SCRIPT_SHA = "script_sha256"
CHECKED_AT = "checked_at"
DEFAULT_DEADLINES = {"10": "0 17:15", "10_final": "0 19:15", "11": PENDING, "13": PENDING}
CARDS = "card-data.json"
RECEIVED = "data/drive-received/{ep}/"
EVENING = "0 18:30"
NEXT_NOON = "1 12:00"


class Item(NamedTuple):
    name: str
    slot: str
    due: str
    paths: tuple
    timestamp: str = ""


# Day offsets are relative to the registry air_date, in Taipei.
ITEMS = {
    1: Item("選題候選池", "*", "-1 21:00", ("{ep}/editorial-intake.preclose.json", LATE_START), "captured_at"),
    2: Item("盤後補料", "*", EVENING, ("{ep}/editorial-intake.postclose-delta.json", LATE_START), "built_at"),
    3: Item("研究重點整理", "*", "0 16:30", ("{ep}/cowork/brief.research.json",)),
    4: Item("行情包", "wed", EVENING, ("{ep}/market-pack.json", "{ep}/recording-market-pack.json"), "fetched_at"),
    5: Item("族群榜", "wed", EVENING, ("{ep}/sector-board.json",), "window.fetched_at"),
    6: Item("產業地圖進度", "wed", EVENING, ("data/industry-map-series-state.json",)),
    7: Item("每週對帳單", "wed", "-1 21:00", ("{ep}/每週對帳單/*.jpg",)),
    8: Item("全市場族群掃描", "fri", EVENING, ("{ep}/biaotai-raw-scan.json",), "metadata.generated_at_asia_taipei"),
    9: Item("族群表態預覽", "fri", EVENING, ("{ep}/biaotai-preview/preview-complete.json",)),
    10: Item("自動選股名單", "fri", DEFAULT_DEADLINES["10"], ("{ep}/research-mainline-shadow-issuance.json",), "issued_at"),
    11: Item("開獎自動入帳", "fri", PENDING, ("{ep}/reveal-daily.json",)),
    12: Item("收回稿子", "*", "0 18:45", (RECEIVED + "r*/" + SCRIPT,), "at"),
    13: Item("收回圖卡", "*", PENDING, (RECEIVED + "cards/r*/" + CARDS,), "at"),
    14: Item("錄音前檢查", "*", "receipt", ("data/recording-preflight/{ep}/latest.json",), CHECKED_AT),
    15: Item("逐字稿", "*", NEXT_NOON, ("{ep}/{ep}-逐字稿.md",)),
    16: Item("字幕", "*", NEXT_NOON, ("{ep}/published-asr.srt",)),
    17: Item("短影音候選", "*", NEXT_NOON, ("{ep}/shorts-candidates.json",)),
    18: Item("聽寫錯字庫", "*", NEXT_NOON, ("data/voice-lexicon-candidates/{ep}.json",)),
}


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


def _matches(value, number):
    return str(value).lower() in (str(number), f"ep{number}")


def _identity(doc, number):
    for key in ("episode", "episode_number", "ep"):
        if key in doc and not _matches(doc[key], number):
            raise ValueError("集號不符")


def _time(doc, field, fallback):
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
                    stamp = stamp.replace(tzinfo=TAIPEI)
                return stamp.astimezone(TAIPEI), "content"
            except (ValueError, OverflowError):
                raise ValueError("時間欄位無效") from None
    return fallback, "mtime"


def _received(root, pattern, number, latest):
    # drive-receive leaves incomplete attempts in place. Only a complete
    # revision supersedes an earlier receipt (r10 comes after r9).
    folder = pattern.parent.parent
    revisions = sorted((int(name[1:]) for name in _names(root, folder)
                        if re.fullmatch(r"r(0|[1-9][0-9]*)", name)), reverse=latest)
    for revision in revisions:
        parent = folder / f"r{revision}"
        try:
            raw, _ = _read(root, parent / "receipt.json")
            receipt = _json(raw)
        except FileNotFoundError:
            continue
        if not isinstance(receipt, dict):
            raise ValueError("收件記錄格式錯誤")
        if receipt.get("complete") is False:
            continue
        if receipt.get("complete") is not True:
            raise ValueError("缺完整收件標記")
        _identity(receipt, number)
        if type(receipt.get("revision")) is not int or receipt["revision"] != revision:
            raise ValueError("收件版號不符")
        return parent / pattern.name, receipt, hashlib.sha256(raw).hexdigest()
    raise ValueError("尚無完整收件記錄")


# Producer payloads, not timestamps or schema labels, establish non-emptiness.
DATA_FIELDS = {
    1: ("candidate_union", list), 3: ("required_inputs", list),
    4: ("rows", list), 5: ("rows", list), 8: ("evidence", list),
    17: ("candidates", list), 18: ("candidates", list),
}


def _validate(doc, index, number, draft, late_start):
    data_index = 1 if late_start else index
    if data_index in DATA_FIELDS:
        key, kind = DATA_FIELDS[data_index]
        if not isinstance(doc.get(key), kind) or not any(doc[key]):
            raise ValueError(f"缺少有效資料 {key}")
    if data_index == 2:
        delta = doc.get("market_delta")
        rows = delta.get("rows") if isinstance(delta, dict) else None
        if not isinstance(rows, list) or not any(isinstance(row, dict) and row.get("date") and
                                                 row.get("market") and row.get("index_close") for row in rows):
            raise ValueError("缺盤後行情 market_delta.rows")
    if index == 3:
        task = doc.get("task")
        if not isinstance(task, dict) or not task.get("goal") or not task.get("required_sections"):
            raise ValueError("缺研究任務內容")
    if index == 11:
        series = doc.get("series")
        if not isinstance(series, dict) or not any(
                isinstance(row, dict) and row.get("date") and row.get("open") and row.get("close")
                for rows in series.values() if isinstance(rows, list) for row in rows):
            raise ValueError("缺逐日資料 series")
    if index == 9:
        for key in ("json", "md"):
            if not isinstance(doc.get(key), dict) or not doc[key].get("sha256") or not doc[key].get("bytes"):
                raise ValueError("缺預覽完成記錄")
    if index == 13 and not any(v for k, v in doc.items() if k not in ("episode", "ep", "episode_number", "r")):
        raise ValueError("缺圖卡資料")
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
        if not isinstance(calls, list) or not calls or not all(
                isinstance(call, dict) and call.get("kind") in ("CASH", "STOCK") for call in calls):
            raise ValueError("缺選股或空手紀錄")
    if index == 14:
        if not draft["produced_at"]:
            raise ValueError("缺最新完整稿，無法核對 SHA")
        checked = doc.get(CHECKED_DRAFT)
        if not isinstance(checked, dict) or not checked.get(SCRIPT_SHA):
            raise ValueError("缺版本紀錄，預檢沒記錄檢查的是哪一版稿（缺 SHA）")
        if not _matches(checked.get("episode"), number):
            raise ValueError("預檢集號不符")
        if type(checked.get("revision")) is not int or checked["revision"] != draft["revision"]:
            raise ValueError("未檢查最新 rK 稿件")
        if checked[SCRIPT_SHA] != draft["sha256"]:
            raise ValueError("稿件 SHA 與最新稿不符")
        if "receipt_sha256" in checked and checked["receipt_sha256"] != draft["receipt_sha256"]:
            raise ValueError("預檢收件 SHA 不符")
        stamp = checked.get(CHECKED_AT)
        if not isinstance(stamp, str) or not re.search(r"(Z|[+-]\d\d:?\d\d)$", stamp):
            raise ValueError("缺含時區的預檢時間")


def _inspect(root, path, index, number, draft, latest=False):
    receipt = None
    if index in (12, 13):
        path, receipt, receipt_sha = _received(root, path, number, latest)
    raw, modified = _read(root, path)
    digest = hashlib.sha256(raw).hexdigest()
    doc = {}
    late_start = path.name == Path(LATE_START).name
    if path.suffix == ".json":
        doc = _json(raw)
        if not isinstance(doc, dict):
            raise ValueError("預期 JSON 物件")
        _validate(doc, index, number, draft, late_start)
    elif index == 7:
        if len(raw) < MIN_JPEG_BYTES or not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("JPEG 太小或格式錯誤")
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
    if index == 14 and stamp < datetime.fromisoformat(draft["produced_at"]):
        raise ValueError("預檢早於收稿")
    result = dict(path=str(path), bytes=len(raw), sha256=digest, produced_at=stamp.isoformat(), time_source=source)
    if receipt:
        result.update(revision=receipt["revision"], receipt_sha256=receipt_sha)
    return result


def _due(air, rule):
    offset, clock = rule.split()
    return datetime.fromisoformat(f"{air}T{clock}+08:00") + timedelta(days=int(offset))


def _paths(root, index, number):
    for template in ITEMS[index].paths:
        path = Path(template.format(ep=f"ep{number}"))
        if index != 7:
            yield path
            continue
        for name in sorted(_names(root, path.parent)):
            label = re.match(r"ep([0-9]+)", name, re.I)
            if name.endswith(".jpg") and not name.startswith(".") and (not label or int(label[1]) == number):
                yield path.parent / name


def _cell(root, index, number, slot, air, now, draft, deadlines):
    item = ITEMS[index]
    cell = dict(name=item.name, path=item.paths[0].format(ep=f"ep{number}"), status="not_applicable",
                bytes=None, sha256=None, produced_at=None, time_source=None, deadline=None, reason=None)
    if item.slot not in ("*", slot):
        return cell

    rule = EVENING if index == 3 and slot == "fri" else item.due
    if str(index) in DEFAULT_DEADLINES:
        rule = deadlines[str(index)]
    if index == 14:
        # #12 measures first delivery. #14 must use the highest complete rK.
        if draft["produced_at"]:
            try:
                draft = _inspect(root, next(_paths(root, 12, number)), 12, number, None, latest=True)
            except (OSError, ValueError):
                cell.update(status="missing", reason="最新稿或收件記錄無法核對", check_error=True)
                return cell
            cell["draft_revision"] = draft["revision"]
            cell["draft_sha256"] = draft["sha256"]
        due = (datetime.fromisoformat(draft["produced_at"]) + timedelta(minutes=15)
               if draft["produced_at"] else None)
    else:
        due = None if rule == PENDING else _due(air, rule)
    if index == 10:
        cell["final_deadline"] = _due(air, deadlines["10_final"]).isoformat()
    cell["deadline"] = due.isoformat() if due else None
    reason = "找不到檔案"
    try:
        for path in _paths(root, index, number):
            try:
                result = _inspect(root, path, index, number, draft)
            except FileNotFoundError:
                continue
            except UnicodeDecodeError:
                reason = "文字非 UTF-8"
            except ValueError as exc:
                reason = str(exc)
            except OSError as exc:
                reason = f"無法讀取檔案（{type(exc).__name__}）"
            else:
                if not cell["produced_at"] or result["produced_at"] < cell["produced_at"]:
                    cell.update(result)
    except FileNotFoundError:
        pass
    except OSError as exc:
        reason = f"無法讀取目錄（{type(exc).__name__}）"
    if cell["produced_at"]:
        reason = None
    if rule == PENDING:
        cell.update(status="undefined", reason="期限待 t11 確認" + (f"，{reason}" if reason else ""))
    elif due is None:
        # No script means the 15-minute timer hasn't started. Only #12 can alert.
        cell.update(status="not_due" if draft["status"] == "not_due" else "missing",
                    reason="尚無完整稿，無法核對 SHA 或起算期限")
    elif now < due:
        cell.update(status="not_due", reason=reason)
    elif reason:
        cell.update(status="missing", reason=reason)
    elif datetime.fromisoformat(cell["produced_at"]) > due:
        cell.update(status="late", reason="產出超過期限")
    else:
        cell.update(status="ok")
    return cell


def build_grid(root, now, deadlines=None):
    now = now.astimezone(TAIPEI)
    deadlines = {**DEFAULT_DEADLINES, **(deadlines or {})}
    try:
        registry = _json(_read(root, Path("episode-registry.json"))[0])
    except ValueError:
        raise ValueError("registry 格式錯誤") from None
    entries = registry.get("episodes") if isinstance(registry, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ValueError("registry 缺 episodes")
    episodes = {}
    errors = {}
    for key, entry in entries.items():
        if not re.fullmatch(r"ep[1-9][0-9]*", key):
            errors["registry-key"] = "registry 集號格式錯誤"
            continue
        number = int(key[2:])
        if number < 77:
            continue
        try:
            if not isinstance(entry, dict):
                raise ValueError
            _identity(entry, number)
            air = date.fromisoformat(entry["air_date"])
            if air > now.date() + timedelta(days=1):
                continue
            slot = entry["slot_type"]
            if slot not in ("wed", "fri"):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            errors["registry:" + key] = f"{key.upper()} registry 集數資料無效"
            continue
        cells = {}
        for index in ITEMS:
            cells[str(index)] = _cell(root, index, number, slot, air, now, cells.get("12"), deadlines)
        episodes[key] = dict(air_date=str(air), slot_type=slot, cells=cells)
    if not episodes:
        raise ValueError("registry 缺 EP77 起應檢集數")
    grid = dict(schema="jcv.podcast-grid/v1", checked_at=now.isoformat(), episodes=episodes)
    for key, row in episodes.items():
        if row["cells"]["14"].get("check_error"):
            errors["receipt:" + key] = f"{key.upper()} 錄音前檢查無法核對 data/drive-received/{key}/r*/receipt.json 或稿件，期限無法起算"
    if errors:
        grid["errors"] = errors
    return grid
