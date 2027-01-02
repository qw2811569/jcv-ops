#!/usr/bin/env python3
"""List pending HA-inbox rulings and run configured read-only repo checks.

Production uses pinned Python 3.14 (`/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B`).
Standard library only, still compatible with Python 3.9.
Never modifies HA-inbox.md, never adds schedules, never sends notifications,
and redacts URL query parameters and secret-like strings from output.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# Configurable keyword and alias tables (easy to extend)
# ---------------------------------------------------------------------------

DEFAULT_INBOX_PATH = Path("/Volumes/JCV-Projects/tools/handoff/HA-inbox.md")
DEFAULT_PROD_CHECKS = Path("/Volumes/JCV-Projects/runtime/jcv-ops/ha-pending/prod-checks.json")
DEFAULT_PROD_WATCH_STATE = Path("~/Library/Logs/jiucai-disk-watch/prod-watch-state.json")
PROD_WATCH_ALERT_AGE = timedelta(hours=24)
PROD_WATCH_FUTURE_SKEW = timedelta(minutes=5)
PROD_WATCH_INBOX_WINDOW = timedelta(days=7)
FIX_DATE_PREFIX_RE = re.compile(
    r"修好日[\s：:]*(?:(?P<y>\d{4})-(?P<ym>\d{1,2})-(?P<yd>\d{1,2})|(?P<m>\d{1,2})/(?P<d>\d{1,2}))(?![\d/\-])"
)
FIX_DATE_SUFFIX_RE = re.compile(
    r"(?<![\d/\-])(?:(?P<y>\d{4})-(?P<ym>\d{1,2})-(?P<yd>\d{1,2})|(?P<m>\d{1,2})/(?P<d>\d{1,2}))[\s：:]*修好(?![不日])"
)
FIX_CANCEL_RE = re.compile(r"取消排期")
# 僅匹配已知的 prod-watch 告警鍵前綴，避免把說明中的中文片語或錯誤碼冒號當成別的告警鍵。
OTHER_ALERT_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:disk|launchd|http|imap|hygiene|worker_stuck|produce):[A-Za-z0-9:._-]+"
)
# 2027-01-03 起才啟用嚴格的同路徑回覆配對，避免歷史已回舊行一次變成未回。
STRICT_REPLY_MATCH_START = date(2027, 1, 3)
PROD_TIMEOUT = 60
PROD_TOTAL_TIMEOUT = 300
PROD_STDOUT_LIMIT = 64 * 1024
PROD_STATUS = {
    "ok": "正常", "stale": "過期", "empty": "空白", "log_error": "log 有錯",
    "read_error": "讀不到",
}
TZ_TAIPEI = timezone(timedelta(hours=8))

IGNORED_AUTHOR_REGEX = re.compile(r"^HA(?:$|[^A-Za-z0-9_-])")
IGNORED_AUTHOR_SUBSTRINGS = ("agy-watcher",)
IGNORED_AUTHOR_PREFIXES = ("prod-watch",)

# Only malformed lines need a keyword hint. Never gate a parsed request on this list.
REQUEST_KEYWORDS = (
    "請裁",
    "請 HA",
    "請HA",
    "請回",
    "要你選",
    "要你准",
    "放行",
    "回 A 或 B",
    "選 A 或 B",
    "請選",
    "請准",
    "建議准",
    "建議 A",
    "A（建議）",
    "A(建議)",
    "建議選",
    "請轉本人",
    "請轉問本人",
    "轉本人",
    "請本人選",
    "請本人",
    "待本人選",
    "待本人",
    "請決",
    "要裁",
    "要不要",
    "是否准",
    "是否授權",
    "是否接受",
    "可否",
    "准不准",
    "請確認",
    "請告知",
    "請認領",
    "等你准",
    "等你一個字",
    "請回「",
    "問本人",
    "要回",
    "要 HA",
    "等 Accept",
)

# Match the whole field so requests such as 知悉後回一行 stay visible.
NO_REPLY_EXACT = ("知悉", "不需處理")

NO_REPLY_KEYWORDS = (
    "不用回",
    "現在不用回",
    "無須回",
    "無需回",
    "不必回",
    "不需回",
    "不用裁",
    "現在不用裁",
    "不需裁",
    "無需裁",
    "無須裁",
    "不必裁",
    "先知會",
    "不需選擇",
    "（告知）",
    "（告知，",
    "(告知)",
    "告知，無需裁示",
)

FORWARD_TO_OWNER_KEYWORDS = (
    "轉本人",
    "轉問本人",
    "已轉本人",
    "等本人",
    "待本人",
)

FORWARD_NEGATION_PATTERNS = (
    "不轉本人",
    "不用轉本人",
    "不需轉本人",
    "不必轉本人",
    "無須轉本人",
    "無需轉本人",
    "未轉本人",
    "非轉本人",
    "不用問本人",
    "不問本人",
    "不用等本人",
    "不需等本人",
) + tuple(
    f"{neg}再{action}本人"
    for neg in ("不", "不用", "不需", "不需要", "不必", "不要", "無須", "無需", "毋須", "毋需", "未")
    for action in ("轉", "轉問", "等", "待", "等待")
)

HA_CLOSED_PREFIX_RE = re.compile(r"^已結(?:案)?(?:$|[：:，,。；;、\s（(])")
OWNER_RESOLVED_AUTHOR_RE = re.compile(
    r"^HA\s*轉本人(?:同意|簽核|指示)(?:$|[^後前才再時之以嗎呢？?])"
)
OWNER_RESOLVED_EXPLICIT_RE = re.compile(
    r"(?:本人原話|本人已(?:回|同意|核准|准|簽|選|撤回|退回|更正|裁示)|"
    r"本人(?:同意|核准|准|簽|選|撤回|退回|更正|裁示)了)"
)
OWNER_CLAUSE_SPLIT_RE = re.compile(r"[，,；;。！!｜\n：]+|:(?!\d\d)")
OWNER_CONDITIONAL_BEFORE_CUES = (
    "若",
    "如果",
    "如",
    "一旦",
    "萬一",
    "假如",
    "假設",
    "等",
    "待",
    "等候",
    "等待",
    "徵求",
    "徵得",
    "請示",
    "請問",
    "確認",
    "看",
    "問",
    "是否",
    "有無",
    "有沒有",
    "未",
    "無",
    "沒",
    "須",
    "需",
    "要",
    "取",
    "得",
    "到",
    "過",
    "想",
    "先",
    "會",
    "能",
)
OWNER_CONDITIONAL_AFTER_START = (
    "嗎",
    "呢",
    "？",
    "?",
    "後",
    "前",
    "才",
    "再",
    "就",
    "時",
    "的話",
    "與否",
    "否",
    "之",
    "以",
    "待",
    "未",
)
OWNER_CONDITIONAL_AFTER_ANY = (
    "嗎",
    "呢",
    "？",
    "?",
    "與否",
    "的話",
)

AUTHOR_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "ops": ("t8", "asst-ops", "jcv-ops"),
    "selfmedia": ("t9", "asst-selfmedia", "jcv-self-media", "p5"),
    "courses": ("t10", "asst-courses", "jcv-courses", "p4"),
    "podcast": ("t11", "asst-podcast", "jcv-podcast", "p3"),
    "pd": ("t12", "asst-pd", "portfolio-dashboard"),
}

# ---------------------------------------------------------------------------
# Internal patterns
# ---------------------------------------------------------------------------

TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})\s*(?:[（(][^）)]*[）)])?\s*(\d{2}):(\d|x)(\d|x)",
    re.IGNORECASE,
)
MONTH_DAY_TS_RE = re.compile(
    r"(\d{1,2})/(\d{1,2})\s+(\d{2}):(\d|x)(\d|x)",
    re.IGNORECASE,
)
INLINE_HA_DONE_RE = re.compile(r"→\s*HA\s*已(?:處理|讀)")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
URL_RE = re.compile(r"https?://[^\s｜（）()「」』】、，,；;]+")
PATH_TOKEN_RE = re.compile(
    r"(?:~/[^\s｜（）()「」』】、，,；;]+|/Volumes/[^\s｜（）()「」』】、，,；;]+|(?<![\w./-])(?:\.\./)*(?:\./)?(?:tools|prod-requests|briefs|handoff|HA-inbox|docs)/[^\s｜（）()「」』】、，,；;]+)"
)
TRAILING_PARENS_RE = re.compile(r"(?:（[^）]*）|\([^)]*\))+\s*$")
PLACEHOLDER_PATHS = frozenset({"", "-", "—", "(無)", "（無）", "（無檔）", "(無檔)"})

REPLY_CLAUSE_RE = re.compile(r"回\s*((?:[^：。\n｜:]|:(?=[\dxX]{2}))+)")
REPLY_LINE_RE = re.compile(r"回\s*(\d+)(?:\s*[–—~-]\s*(\d+))?\s*行")
REPLY_ITEM_RE = re.compile(
    r"(?:(?P<author>[A-Za-z][A-Za-z0-9_-]{0,30})\s+)?"
    r"(?:(?P<month>\d{1,2})/(?P<day>\d{1,2})\s+)?"
    r"(?P<h1>\d{1,2}):(?P<m1a>\d|x)(?P<m1b>\d|x)"
    r"(?:\s*[–—~-]\s*(?P<h2>\d{1,2}):(?P<m2a>\d|x)(?P<m2b>\d|x))?",
    re.IGNORECASE,
)

PART_OF_DAY_HOURS = {
    "早上": 9,
    "上午": 9,
    "中午": 12,
    "下午": 15,
    "傍晚": 18,
    "晚上": 21,
    "晚": 21,
}

DEADLINE_PATTERNS = (
    # (kind, regex)
    ("ymd_hm", re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})(?!:\d)")),
    ("md_hm", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})(?!:\d)")),
    ("md_pod", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})\s*(早上|上午|中午|下午|傍晚|晚上|晚)")),
    ("md", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\s*(?:/|\d|:))")),
    ("hm", re.compile(r"(?<![:\d])(\d{1,2}):(\d{2})(?![:\d])")),
)

DEADLINE_AFTER_CUES = (
    "前",
    "以前",
    "之前",
    "止",
    "截止",
    "再檢查",
    "重驗",
    "沒放行",
    "沒回",
    "未准",
)
DEADLINE_BEFORE_CUES = (
    "期限",
    "截止",
    "最晚",
    "最好",
    "預計",
)
DEADLINE_AFTER_EXCLUDE = (
    "那行",
    "那則",
    "不做",
    "放棄",
    "落空",
    "開始前",
    "後",
    "已",
    "收據",
    "完成",
    "換版",
)
DEADLINE_BEFORE_EXCLUDE = ("回 ", "回")

SECRET_PATTERNS = (
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,})\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"), "[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(token|secret|password|passwd|api[_-]?key|access[_-]?key|bearer)\s*([:=：＝])\s*([^\s｜,;\"'，；）)]+)"
        ),
        r"\1\2[REDACTED]",
    ),
)


@dataclass(frozen=True)
class ParsedTime:
    dt: datetime
    precision: str  # "exact", "10min", "hour"
    hour: int
    minute: int


@dataclass(frozen=True)
class InboxEntry:
    line_no: int
    raw_line: str
    ts_raw: str
    dt: datetime
    ts_precision: str
    author: str
    raw_path: str
    norm_paths: frozenset[str]
    content: str
    last_col: str
    has_five_cols: bool
    is_ha: bool
    is_ignored_author: bool


@dataclass(frozen=True)
class UnparsedRequest:
    line_no: int
    raw_line: str
    ts_raw: str
    dt: datetime | None
    ts_precision: str
    author: str
    content: str


@dataclass(frozen=True)
class Deadline:
    dt: datetime
    label: str


@dataclass(frozen=True)
class ClassifiedItem:
    entry: InboxEntry | UnparsedRequest
    status: str  # "pending" | "waiting_owner" | "replied" | "format_error"
    deadline: Deadline | None
    matched_ha: InboxEntry | None


def is_ha_author(author: str) -> bool:
    return bool(IGNORED_AUTHOR_REGEX.match(author.strip()))


def is_ignored_non_ha_author(author: str) -> bool:
    low = author.strip().lower()
    return low.startswith(IGNORED_AUTHOR_PREFIXES) or any(
        sub.lower() in low for sub in IGNORED_AUTHOR_SUBSTRINGS
    )


def parse_timestamp(raw_ts: str, now_dt: datetime | None = None) -> ParsedTime | None:
    text = raw_ts.strip()
    match = TS_RE.match(text)
    if match:
        year_text, month, day, hour_text, ma, mb = match.groups()
    else:
        match = MONTH_DAY_TS_RE.fullmatch(text)
        if not match:
            return None
        year_text = None
        month, day, hour_text, ma, mb = match.groups()

    parsed = _parse_hm_fuzzy(hour_text, ma, mb)
    if parsed is None:
        return None
    hour, minute, precision = parsed
    if year_text is None:
        if now_dt is None:
            return None
        now = now_dt.astimezone(TZ_TAIPEI)
        year = now.year
        # Pick the year before validating the date (Feb 29 may be last year).
        limit = now + timedelta(days=1)
        if (year, int(month), int(day), hour, minute) > (
            limit.year, limit.month, limit.day, limit.hour, limit.minute
        ):
            year -= 1
    else:
        year = int(year_text)
    try:
        dt = datetime(year, int(month), int(day), hour, minute, tzinfo=TZ_TAIPEI)
    except ValueError:
        return None
    return ParsedTime(dt=dt, precision=precision, hour=hour, minute=minute)


def _normalize_url(raw_url: str) -> str:
    cleaned = raw_url.rstrip(".,;:!?。，；：！？）)]」』】")
    parts = urlsplit(cleaned)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = netloc.split("@", 1)[1]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), netloc.lower(), path, "", ""))


def _normalize_file_path(raw_path: str) -> str:
    p = raw_path.strip().rstrip(".,;:!?。，；：！？）)]」』】")
    p = TRAILING_PARENS_RE.sub("", p).strip()
    if p.startswith("/Volumes/JCV-Projects/tools/"):
        p = p[len("/Volumes/JCV-Projects/tools/") :]
    while p.startswith("../") or p.startswith("./"):
        if p.startswith("../"):
            p = p[3:]
        else:
            p = p[2:]
    if p.startswith("tools/"):
        p = p[len("tools/") :]
    return p.rstrip("/")


def extract_normalized_paths(raw_path: str) -> frozenset[str]:
    text = raw_path.strip()
    if text in PLACEHOLDER_PATHS:
        return frozenset()
    keys: set[str] = set()

    for m in MD_LINK_RE.finditer(text):
        target = m.group(1).strip()
        if target.startswith("http://") or target.startswith("https://"):
            keys.add(_normalize_url(target))
        else:
            norm = _normalize_file_path(target)
            if norm and norm not in PLACEHOLDER_PATHS:
                keys.add(norm)

    for m in URL_RE.finditer(text):
        keys.add(_normalize_url(m.group(0)))

    for m in PATH_TOKEN_RE.finditer(text):
        norm = _normalize_file_path(m.group(0))
        if norm and norm not in PLACEHOLDER_PATHS:
            keys.add(norm)

    if not keys:
        stripped = TRAILING_PARENS_RE.sub("", text).strip()
        if stripped and stripped not in PLACEHOLDER_PATHS and not stripped.startswith("回 "):
            norm = _normalize_file_path(stripped)
            if norm and norm not in PLACEHOLDER_PATHS:
                keys.add(norm)

    return frozenset(keys)


def _unparsed_request(line_no: int, body: str, now_dt: datetime | None) -> UnparsedRequest | None:
    if not any(keyword in body for keyword in REQUEST_KEYWORDS):
        return None
    match = TS_RE.match(body) or MONTH_DAY_TS_RE.match(body)
    ts = parse_timestamp(match.group(), now_dt) if match else None
    if not match or not ts:
        return UnparsedRequest(line_no, body, "—", None, "", "—", body)

    # Consume at most one column separator, so an empty author stays empty.
    rest = body[match.end():].lstrip().removeprefix("｜").lstrip()
    # A full-width colon can also separate a secret name from its value.
    parts = re.split(r"[：｜\s]", redact_text(rest), maxsplit=1)
    author = parts[0]
    content = parts[1].strip() if len(parts) > 1 else ""
    if is_ha_author(author) or is_ignored_non_ha_author(author):
        return None
    return UnparsedRequest(line_no, body, match.group(), ts.dt, ts.precision, author or "—", content)


def parse_inbox_lines(
    lines: list[str], now_dt: datetime | None = None,
    *, unparsed: list[UnparsedRequest] | None = None,
) -> tuple[list[InboxEntry], int]:
    entries: list[InboxEntry] = []
    skipped = 0
    for idx, raw_line in enumerate(lines, 1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") or re.match(r"^\d+\.\s", stripped):
            continue
        has_dash = stripped.startswith("- ")
        has_bar = "｜" in stripped
        if not has_dash and not has_bar:
            continue
        body = stripped[2:].strip() if has_dash else stripped
        cols = [c.strip() for c in body.split("｜")]
        ts_parsed = parse_timestamp(cols[0], now_dt=now_dt) if len(cols) >= 4 else None
        if ts_parsed is None:
            skipped += 1
            if unparsed is not None:
                request = _unparsed_request(idx, body, now_dt)
                if request is not None:
                    unparsed.append(request)
            continue
        author = cols[1]
        raw_path = cols[2]
        if len(cols) == 4:
            content = cols[3]
            last_col = cols[3]
            has_five_cols = False
        else:
            content = "｜".join(cols[3:-1]).strip()
            last_col = cols[-1]
            has_five_cols = True
        entries.append(
            InboxEntry(
                line_no=idx,
                raw_line=stripped,
                ts_raw=cols[0],
                dt=ts_parsed.dt,
                ts_precision=ts_parsed.precision,
                author=author,
                raw_path=raw_path,
                norm_paths=extract_normalized_paths(raw_path),
                content=content,
                last_col=last_col,
                has_five_cols=has_five_cols,
                is_ha=is_ha_author(author),
                is_ignored_author=is_ignored_non_ha_author(author),
            )
        )
    return entries, skipped


def _author_tokens_and_groups(author: str) -> tuple[set[str], set[str]]:
    low = author.strip().lower()
    raw_tokens = {tok for tok in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", low)}
    groups: set[str] = set()
    for group_name, aliases in AUTHOR_ALIAS_GROUPS.items():
        for alias in aliases:
            if alias in raw_tokens or alias in low:
                groups.add(group_name)
                break
    return raw_tokens, groups


def _authors_match(req_author: str, ref_author: str) -> bool:
    ref_low = ref_author.strip().lower()
    if not ref_low:
        return False
    req_tokens, req_groups = _author_tokens_and_groups(req_author)
    ref_tokens, ref_groups = _author_tokens_and_groups(ref_low)
    if req_groups and (req_groups & ref_groups):
        return True
    if req_tokens & ref_tokens:
        return True
    return ref_low in req_author.strip().lower()


def _parse_hm_fuzzy(h_str: str, ma_str: str, mb_str: str) -> tuple[int, int, str] | None:
    h = int(h_str)
    if not (0 <= h <= 23):
        return None
    ma = ma_str.lower()
    mb = mb_str.lower()
    if ma == "x":
        if mb != "x":
            return None
        return h, 0, "hour"
    if mb == "x":
        m = int(ma) * 10
        if not (0 <= m <= 59):
            return None
        return h, m, "10min"
    m = int(ma) * 10 + int(mb)
    if not (0 <= m <= 59):
        return None
    return h, m, "exact"


def _time_matches_request(
    req: InboxEntry | UnparsedRequest,
    h1: int,
    m1: int,
    p1: str,
    h2: int | None,
    m2: int | None,
) -> bool:
    req_min_of_day = req.dt.hour * 60 + req.dt.minute
    t1 = h1 * 60 + m1
    if h2 is not None and m2 is not None:
        t2 = h2 * 60 + m2
        lo, hi = (t1, t2) if t1 <= t2 else (t2, t1)
        if req.ts_precision == "10min":
            return not (hi < req_min_of_day or lo > req_min_of_day + 9)
        if req.ts_precision == "hour":
            return not (hi < req_min_of_day or lo > req_min_of_day + 59)
        return lo <= req_min_of_day <= hi

    if p1 == "10min":
        return req.dt.hour == h1 and (req.dt.minute // 10) == (m1 // 10)
    if p1 == "hour":
        return req.dt.hour == h1
    if req.ts_precision == "10min":
        return req.dt.hour == h1 and (m1 // 10) == (req.dt.minute // 10)
    if req.ts_precision == "hour":
        return req.dt.hour == h1
    return req.dt.hour == h1 and req.dt.minute == m1


def _ha_matches_by_reply_ref(req: InboxEntry | UnparsedRequest, ha: InboxEntry) -> bool:
    delta_sec = (ha.dt - req.dt).total_seconds()
    # Allow minor fuzzy rounding / clock skew up to 1h backwards and 72h forward
    if not (-3600 <= delta_sec <= 72 * 3600):
        return False

    combined = f"{ha.author}｜{ha.raw_path}｜{ha.content}"

    for lm in REPLY_LINE_RE.finditer(combined):
        start_ln = int(lm.group(1))
        end_ln = int(lm.group(2)) if lm.group(2) else start_ln
        if start_ln <= req.line_no <= end_ln:
            return True

    for cm in REPLY_CLAUSE_RE.finditer(combined):
        clause = cm.group(1)
        current_author: str | None = None
        for im in REPLY_ITEM_RE.finditer(clause):
            item_author = im.group("author")
            if item_author:
                current_author = item_author
            if not current_author:
                continue
            if not _authors_match(req.author, current_author):
                continue
            month_s, day_s = im.group("month"), im.group("day")
            if month_s and day_s:
                if int(month_s) != req.dt.month or int(day_s) != req.dt.day:
                    continue
            t1 = _parse_hm_fuzzy(im.group("h1"), im.group("m1a"), im.group("m1b"))
            if t1 is None:
                continue
            h1, m1, p1 = t1
            h2 = m2 = None
            if im.group("h2") is not None:
                t2 = _parse_hm_fuzzy(im.group("h2"), im.group("m2a"), im.group("m2b"))
                if t2 is not None:
                    h2, m2, _ = t2
            if _time_matches_request(req, h1, m1, p1, h2, m2):
                return True
    return False


def _ha_has_explicit_reply_ref(ha: InboxEntry) -> bool:
    combined = f"{ha.author}｜{ha.raw_path}｜{ha.content}"
    if REPLY_LINE_RE.search(combined):
        return True
    for cm in REPLY_CLAUSE_RE.finditer(combined):
        if REPLY_ITEM_RE.search(cm.group(1)):
            return True
    return False


def _ha_matches_by_time_on_same_path(req: InboxEntry | UnparsedRequest, ha: InboxEntry) -> bool:
    delta_sec = (ha.dt - req.dt).total_seconds()
    if not (-3600 <= delta_sec <= 72 * 3600):
        return False
    combined = f"{ha.author}｜{ha.raw_path}｜{ha.content}"
    for cm in REPLY_CLAUSE_RE.finditer(combined):
        for im in REPLY_ITEM_RE.finditer(cm.group(1)):
            if im.group("author"):
                continue
            month_s, day_s = im.group("month"), im.group("day")
            if month_s and day_s and (int(month_s) != req.dt.month or int(day_s) != req.dt.day):
                continue
            t1 = _parse_hm_fuzzy(im.group("h1"), im.group("m1a"), im.group("m1b"))
            if t1 is None:
                continue
            h1, m1, p1 = t1
            h2 = m2 = None
            if im.group("h2") is not None:
                t2 = _parse_hm_fuzzy(im.group("h2"), im.group("m2a"), im.group("m2b"))
                if t2 is not None:
                    h2, m2, _ = t2
            if _time_matches_request(req, h1, m1, p1, h2, m2):
                return True
    return False


def is_waiting_for_ha(entry: InboxEntry) -> bool:
    if entry.is_ha or entry.is_ignored_author or not entry.has_five_cols:
        return False
    last = entry.last_col.strip()
    if not last or last in ("—", "-"):
        return False
    if last in NO_REPLY_EXACT or any(kw in last for kw in NO_REPLY_KEYWORDS):
        return False
    if last.startswith("要 HA 做："):
        action = last.removeprefix("要 HA 做：").strip()
        return action not in ("", "無", "（無）", "(無)", "—", "-")
    return True


def _has_owner_resolved(ha_entry: InboxEntry) -> bool:
    if OWNER_RESOLVED_AUTHOR_RE.match(ha_entry.author.strip()):
        return True
    combined = f"{ha_entry.content}｜{ha_entry.last_col}"
    for clause in OWNER_CLAUSE_SPLIT_RE.split(combined):
        clause_s = clause.strip()
        if not clause_s or "?" in clause_s or "？" in clause_s:
            continue
        for m in OWNER_RESOLVED_EXPLICIT_RE.finditer(clause_s):
            before = clause_s[: m.start()]
            after = clause_s[m.end() :]
            after_s = after.lstrip()
            if any(cue in before for cue in OWNER_CONDITIONAL_BEFORE_CUES):
                continue
            if any(after_s.startswith(cue) for cue in OWNER_CONDITIONAL_AFTER_START):
                continue
            if any(cue in after for cue in OWNER_CONDITIONAL_AFTER_ANY):
                continue
            return True
    return False


def _is_forwarded_to_owner(ha_entry: InboxEntry) -> bool:
    if HA_CLOSED_PREFIX_RE.match(ha_entry.content) or _has_owner_resolved(ha_entry):
        return False
    text = f"{ha_entry.author} {ha_entry.content} {ha_entry.last_col}"
    cleaned = text
    for neg in FORWARD_NEGATION_PATTERNS:
        cleaned = cleaned.replace(neg, "")
    return any(kw in cleaned for kw in FORWARD_TO_OWNER_KEYWORDS)


def _infer_md_datetime(base_dt: datetime, month: int, day: int, hour: int, minute: int) -> datetime | None:
    year = base_dt.year
    try:
        candidate = datetime(year, month, day, hour, minute, tzinfo=TZ_TAIPEI)
    except ValueError:
        # 閏日前一年年底寫無年份的「2/29 前」需嘗試下一年。
        try:
            candidate = datetime(year + 1, month, day, hour, minute, tzinfo=TZ_TAIPEI)
        except ValueError:
            return None
        if (candidate.date() - base_dt.date()).days > 185:
            return None
        return candidate
    if (base_dt.date() - candidate.date()).days > 180:
        try:
            candidate = datetime(year + 1, month, day, hour, minute, tzinfo=TZ_TAIPEI)
        except ValueError:
            return None
    return candidate


def _scan_deadlines_in_text(
    text: str,
    base_dt: datetime,
    *,
    require_cue: bool,
    skip_self_hm: bool,
) -> list[Deadline]:
    found: list[Deadline] = []
    occupied_spans: list[tuple[int, int]] = []

    for kind, pattern in DEADLINE_PATTERNS:
        if not require_cue and kind == "md":
            continue
        for m in pattern.finditer(text):
            s, e = m.start(), m.end()
            if any(not (e <= os_s or s >= os_e) for os_s, os_e in occupied_spans):
                continue
            before = text[max(0, s - 10) : s]
            after = text[e : min(len(text), e + 10)]

            after_stripped = after.lstrip(" ）)」，,。")
            if any(after_stripped.startswith(ex) for ex in DEADLINE_AFTER_EXCLUDE):
                continue
            if any(before.endswith(ex) for ex in DEADLINE_BEFORE_EXCLUDE):
                continue
            if kind == "md":
                if before.rstrip().endswith("第") or after_stripped.startswith(
                    ("輪", "份", "項", "個", "格", "頁", "批", "檔")
                ):
                    continue

            if require_cue:
                has_after = any(after_stripped.startswith(cue) for cue in DEADLINE_AFTER_CUES)
                has_before = any(cue in before for cue in DEADLINE_BEFORE_CUES)
                if not (has_after or has_before):
                    continue

            if kind == "ymd_hm":
                y, mo, d, h, mi = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
                if not (0 <= h <= 23 and 0 <= mi <= 59):
                    continue
                try:
                    dt = datetime(y, mo, d, h, mi, tzinfo=TZ_TAIPEI)
                except ValueError:
                    continue
                label = f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
            elif kind == "md_hm":
                mo, d, h, mi = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                if not (0 <= h <= 23 and 0 <= mi <= 59):
                    continue
                dt = _infer_md_datetime(base_dt, mo, d, h, mi)
                if dt is None:
                    continue
                label = f"{mo}/{d} {h:02d}:{mi:02d}"
            elif kind == "md_pod":
                mo, d, pod = int(m.group(1)), int(m.group(2)), m.group(3)
                h = PART_OF_DAY_HOURS[pod]
                dt = _infer_md_datetime(base_dt, mo, d, h, 0)
                if dt is None:
                    continue
                label = f"{mo}/{d} {pod}"
            elif kind == "md":
                mo, d = int(m.group(1)), int(m.group(2))
                dt = _infer_md_datetime(base_dt, mo, d, 23, 59)
                if dt is None:
                    continue
                label = f"{mo}/{d}"
            else:  # "hm"
                h, mi = int(m.group(1)), int(m.group(2))
                if not (0 <= h <= 23 and 0 <= mi <= 59):
                    continue
                if skip_self_hm and h == base_dt.hour and mi == base_dt.minute:
                    continue
                dt = datetime(base_dt.year, base_dt.month, base_dt.day, h, mi, tzinfo=TZ_TAIPEI)
                if dt < base_dt - timedelta(minutes=1):
                    dt += timedelta(days=1)
                label = f"{h:02d}:{mi:02d}"

            if dt >= base_dt - timedelta(minutes=1):
                occupied_spans.append((s, e))
                found.append(Deadline(dt=dt, label=label))

    return found


def extract_deadline(entry: InboxEntry) -> Deadline | None:
    # Tier 1: explicit deadline cues in last_col and content
    candidates = _scan_deadlines_in_text(
        entry.last_col, entry.dt, require_cue=True, skip_self_hm=False
    )
    if entry.has_five_cols:
        candidates.extend(
            _scan_deadlines_in_text(
                entry.content, entry.dt, require_cue=True, skip_self_hm=True
            )
        )
    if not candidates:
        # Tier 2: bare time/date in last_col only
        candidates = _scan_deadlines_in_text(
            entry.last_col, entry.dt, require_cue=False, skip_self_hm=False
        )
    if not candidates:
        return None
    candidates.sort(key=lambda d: d.dt)
    return candidates[0]


def redact_text(text: str) -> str:
    def _strip_url(match: re.Match[str]) -> str:
        return _normalize_url(match.group(0))

    cleaned = URL_RE.sub(_strip_url, text)
    for pattern, repl in SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def redact_path(raw_path: str) -> str:
    stripped = raw_path.strip()
    if not stripped:
        return "（無）"
    return redact_text(stripped)


def make_summary(entry: InboxEntry, max_chars: int = 80) -> str:
    if entry.has_five_cols and entry.last_col:
        raw = f"{entry.last_col}｜{entry.content}" if entry.content else entry.last_col
    else:
        raw = entry.content
    text = raw.replace("**", "")
    text = re.sub(r"\s+", " ", text).strip()
    text = redact_text(text)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def classify_entries(
    entries: list[InboxEntry],
    since_dt: datetime | None = None,
    *, unparsed: list[UnparsedRequest] | None = None,
) -> dict[str, list]:
    ha_entries = [e for e in entries if e.is_ha]
    pending: list[ClassifiedItem] = []
    waiting_owner: list[ClassifiedItem] = []
    replied: list[ClassifiedItem] = []
    format_errors: list[ClassifiedItem] = []
    unmatched_replies: list[InboxEntry] = []

    strict_candidates: list[InboxEntry] = [
        e for e in entries
        if e.dt.astimezone(TZ_TAIPEI).date() >= STRICT_REPLY_MATCH_START
        and is_waiting_for_ha(e)
        and not INLINE_HA_DONE_RE.search(e.raw_line)
    ]
    strict_matches: dict[int, list[InboxEntry]] = {e.line_no: [] for e in strict_candidates}
    for ha in ha_entries:
        if ha.dt.astimezone(TZ_TAIPEI).date() < STRICT_REPLY_MATCH_START:
            continue
        prior_same_path = [
            req for req in strict_candidates
            if req.line_no < ha.line_no and req.norm_paths and ha.norm_paths and (req.norm_paths & ha.norm_paths)
        ]
        if _ha_has_explicit_reply_ref(ha):
            matched_any = False
            for req in strict_candidates:
                if req.line_no >= ha.line_no:
                    continue
                if _ha_matches_by_reply_ref(req, ha) or (
                    req in prior_same_path and _ha_matches_by_time_on_same_path(req, ha)
                ):
                    strict_matches[req.line_no].append(ha)
                    matched_any = True
            if not matched_any and prior_same_path:
                unmatched_replies.append(ha)
        elif len(prior_same_path) == 1:
            strict_matches[prior_same_path[0].line_no].append(ha)
        elif len(prior_same_path) >= 2:
            exact_col3 = [req for req in prior_same_path if req.raw_path.strip() == ha.raw_path.strip()]
            if len(exact_col3) == 1:
                strict_matches[exact_col3[0].line_no].append(ha)
            else:
                unmatched_replies.append(ha)

    for entry in entries:
        if since_dt is not None and entry.dt < since_dt:
            continue
        missing_request = not entry.has_five_cols and not entry.is_ha and not entry.is_ignored_author
        if not missing_request and not is_waiting_for_ha(entry):
            continue

        if INLINE_HA_DONE_RE.search(entry.raw_line):
            replied.append(
                ClassifiedItem(
                    entry=entry,
                    status="replied",
                    deadline=extract_deadline(entry),
                    matched_ha=None,
                )
            )
            continue

        if entry.line_no in strict_matches:
            matches = strict_matches[entry.line_no]
        else:
            matches = []
            for ha in ha_entries:
                if ha.line_no <= entry.line_no:
                    continue
                path_hit = bool(entry.norm_paths and ha.norm_paths and (entry.norm_paths & ha.norm_paths))
                ref_hit = _ha_matches_by_reply_ref(entry, ha)
                if path_hit or ref_hit:
                    matches.append(ha)

        deadline = extract_deadline(entry)
        if not matches and missing_request:
            format_errors.append(
                ClassifiedItem(entry=entry, status="format_error", deadline=None, matched_ha=None)
            )
        elif not matches:
            pending.append(
                ClassifiedItem(
                    entry=entry,
                    status="pending",
                    deadline=deadline,
                    matched_ha=None,
                )
            )
        else:
            latest_ha = matches[-1]
            if _is_forwarded_to_owner(latest_ha):
                waiting_owner.append(
                    ClassifiedItem(
                        entry=entry,
                        status="waiting_owner",
                        deadline=deadline,
                        matched_ha=latest_ha,
                    )
                )
            else:
                replied.append(
                    ClassifiedItem(
                        entry=entry,
                        status="replied",
                        deadline=deadline,
                        matched_ha=latest_ha,
                    )
                )

    if unparsed:
        first_line = next((e.line_no for e in entries if since_dt is None or e.dt >= since_dt), None)
        for request in unparsed:
            if request.dt is None:
                if first_line is None or request.line_no <= first_line:
                    continue
            elif since_dt is not None and request.dt < since_dt:
                continue
            elif request.author != "—" and (
                INLINE_HA_DONE_RE.search(request.raw_line)
                or any(ha.line_no > request.line_no and _ha_matches_by_reply_ref(request, ha)
                       for ha in ha_entries)
            ):
                continue
            format_errors.append(ClassifiedItem(request, "format_error", None, None))
        format_errors.sort(key=lambda item: item.entry.line_no)

    if since_dt is not None:
        unmatched_replies = [ha for ha in unmatched_replies if ha.dt >= since_dt]

    def _sort_key(item: ClassifiedItem) -> tuple[int, datetime, datetime, int]:
        if item.deadline is not None:
            return (0, item.deadline.dt, item.entry.dt, item.entry.line_no)
        return (1, item.entry.dt, item.entry.dt, item.entry.line_no)

    pending.sort(key=_sort_key)
    waiting_owner.sort(key=_sort_key)
    return {
        "pending": pending,
        "waiting_owner": waiting_owner,
        "replied": replied,
        "format_errors": format_errors,
        "unmatched_replies": unmatched_replies,
    }


def _format_duration_hours(delta: timedelta) -> str:
    minutes = int(round(delta.total_seconds() / 60.0))
    sign = "-" if minutes < 0 else ""
    minutes = abs(minutes)
    if minutes < 60:
        return f"{sign}{minutes}m"
    hours = minutes / 60.0
    if hours >= 24.0:
        days = int(hours // 24)
        rem_h = hours - days * 24
        return f"{sign}{days}d{rem_h:.1f}h"
    return f"{sign}{hours:.1f}h"


def _format_elapsed(now_dt: datetime, entry_dt: datetime) -> str:
    delta = now_dt - entry_dt
    if delta.total_seconds() < 0:
        return "0m"
    return _format_duration_hours(delta)


def _format_remaining(now_dt: datetime, deadline_dt: datetime) -> str:
    delta = deadline_dt - now_dt
    if delta.total_seconds() < 0:
        return f"已逾 {_format_duration_hours(-delta)}"
    return f"剩 {_format_duration_hours(delta)}"


def _serialize_item(item: ClassifiedItem, now_dt: datetime) -> dict[str, object]:
    e = item.entry
    if isinstance(e, UnparsedRequest):
        return {
            "kind": "unparsed",
            "line_no": e.line_no,
            "time": e.dt.strftime("%Y-%m-%d %H:%M") if e.dt else "—",
            "time_raw": redact_text(e.ts_raw),
            "author": redact_text(e.author),
            "summary": redact_text(e.content)[:40],
            "status": item.status,
        }
    elapsed_hours = round(max(0.0, (now_dt - e.dt).total_seconds() / 3600.0), 2)
    payload: dict[str, object] = {
        "line_no": e.line_no,
        "time": e.dt.strftime("%Y-%m-%d %H:%M"),
        "time_raw": redact_text(e.ts_raw),
        "author": redact_text(e.author),
        "path": redact_path(e.raw_path),
        "summary": make_summary(e),
        "elapsed_hours": elapsed_hours,
        "elapsed_text": _format_elapsed(now_dt, e.dt),
        "status": item.status,
    }
    if item.status == "format_error":
        payload["kind"] = "missing_request_col"
    if item.deadline is not None:
        rem_hours = round((item.deadline.dt - now_dt).total_seconds() / 3600.0, 2)
        payload["deadline"] = {
            "label": item.deadline.label,
            "iso": item.deadline.dt.isoformat(timespec="minutes"),
            "remaining_hours": rem_hours,
            "remaining_text": _format_remaining(now_dt, item.deadline.dt),
        }
    else:
        payload["deadline"] = None
    if item.matched_ha is not None:
        payload["matched_ha_time"] = item.matched_ha.dt.strftime("%Y-%m-%d %H:%M")
    return payload


def format_report(
    classified: dict[str, list[ClassifiedItem]],
    *,
    now_dt: datetime,
    skipped_count: int,
    inbox_path: Path,
) -> str:
    pending = classified["pending"]
    waiting = classified["waiting_owner"]
    replied = classified["replied"]
    format_errors = classified["format_errors"]

    lines: list[str] = []
    lines.append(
        f"HA-inbox 待裁清單（基準 {now_dt.strftime('%Y-%m-%d %H:%M')} | "
        f"未回 {len(pending)} | 等本人 {len(waiting)} | 已回 {len(replied)} | "
        f"格式不符 {len(format_errors)} | 跳過 {skipped_count}）"
    )
    lines.append(f"來源：{inbox_path}")
    lines.append("")
    lines.append(f"## 未回（{len(pending)}）")
    if not pending:
        lines.append("（無）")
    else:
        for item in pending:
            e = item.entry
            dl_part = ""
            if item.deadline is not None:
                dl_part = f" | 期限 {item.deadline.label}（{_format_remaining(now_dt, item.deadline.dt)}）"
            lines.append(
                f"- {e.dt.strftime('%Y-%m-%d %H:%M')}｜{redact_text(e.author)}｜{redact_path(e.raw_path)}｜"
                f"{make_summary(e)}（已過 {_format_elapsed(now_dt, e.dt)}{dl_part}）"
            )

    lines.append("")
    lines.append(f"## 等本人（{len(waiting)}）")
    if not waiting:
        lines.append("（無）")
    else:
        for item in waiting:
            e = item.entry
            dl_part = ""
            if item.deadline is not None:
                dl_part = f" | 期限 {item.deadline.label}（{_format_remaining(now_dt, item.deadline.dt)}）"
            ha_part = ""
            if item.matched_ha is not None:
                ha_part = f"；HA {item.matched_ha.dt.strftime('%m/%d %H:%M')} 轉本人"
            lines.append(
                f"- {e.dt.strftime('%Y-%m-%d %H:%M')}｜{redact_text(e.author)}｜{redact_path(e.raw_path)}｜"
                f"{make_summary(e)}（已過 {_format_elapsed(now_dt, e.dt)}{dl_part}{ha_part}）"
            )

    lines.append("")
    if any(isinstance(item.entry, UnparsedRequest) for item in format_errors):
        lines.append("## 格式不符（缺要求欄或跳過行含要求）")
    else:
        lines.append("## 格式不符（缺要求欄）")
    if not format_errors:
        lines.append("（無）")
    for item in format_errors:
        e = item.entry
        lines.append(
            f"- 第 {e.line_no} 行｜{redact_text(e.ts_raw)}｜{redact_text(e.author)}｜{redact_text(e.content)[:40]}"
        )

    for ha in classified.get("unmatched_replies") or []:
        lines.append(
            f"回覆對不到是哪一則：第 {ha.line_no} 行｜{ha.dt.strftime('%Y-%m-%d %H:%M')}｜"
            f"{redact_path(ha.raw_path)}｜{redact_text(ha.content)[:60]}"
        )

    return "\n".join(lines)


def analyze_inbox(
    inbox_path: Path,
    *,
    now_dt: datetime,
    since_dt: datetime | None = None,
) -> dict[str, object]:
    raw_text = inbox_path.read_text(encoding="utf-8", errors="replace")
    raw_lines = raw_text.splitlines()
    unparsed: list[UnparsedRequest] = []
    entries, skipped = parse_inbox_lines(raw_lines, now_dt=now_dt, unparsed=unparsed)
    classified = classify_entries(entries, since_dt=since_dt, unparsed=unparsed)
    return {
        "entries_count": len(entries),
        "skipped_count": skipped,
        "classified": classified,
        "now_dt": now_dt,
        "entries": entries,
        "raw_lines": raw_lines,
    }


def _parse_iso_now(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ_TAIPEI)
    return dt.astimezone(TZ_TAIPEI)


def _parse_since(raw: str) -> datetime:
    dt = datetime.strptime(raw.strip(), "%Y-%m-%d")
    return dt.replace(tzinfo=TZ_TAIPEI)


def run_self_test() -> dict[str, object]:
    """Run built-in isolated synthetic checks without touching any real inbox file."""
    sample = "\n".join(
        [
            "# Sample HA-inbox",
            "1. Doc rule line",
            "- bad-line-without-enough-cols",
            "- no-date｜t8｜cards/bad.md｜內容｜請裁",
            "- 2026-12-12 00:01｜asst-pd｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜門檻問題｜A（建議）改 10；B 維持 20",
            "- 2026-12-12 02:05｜P3 主控（t11）｜/Volumes/JCV-Projects/tools/briefs/p3/RULING.md｜JP-37｜請回 A 或 B，最好 12/13 前",
            "- 2026-12-12 02:5x｜agy-watcher｜cards/watch.md｜監控異常｜請回",
            "- 2026-12-12 05:0x｜HA｜/Volumes/JCV-Projects/tools/briefs/p3/RULING.md｜回 t11 02:05：已轉本人｜不用回",
            "- 2026-12-12 07:57｜asst-pd｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜08:30 再檢查｜A（建議）改 10",
            "- 2026-12-12 08:0x｜HA｜/Volumes/JCV-Projects/tools/briefs/pd/RUN.md｜回 asst-pd 00:01、07:57：裁 A｜不用回",
            "- 2026-12-12 09:10｜t10｜https://example.com/pr/1?token=secret123｜有 pipe | 測試，最晚 12/14 晚上前｜請裁 token=abc123",
            "- 2026-12-12 10:00｜t8｜cards/info.md｜純報告｜不用回",
        ]
    )
    now_dt = datetime(2026, 12, 12, 12, 0, tzinfo=TZ_TAIPEI)
    with tempfile.TemporaryDirectory(prefix="ha-pending-selftest-") as tmp:
        sample_file = Path(tmp) / "HA-inbox.sample.md"
        sample_file.write_text(sample, encoding="utf-8")
        res = analyze_inbox(sample_file, now_dt=now_dt)

    classified = res["classified"]
    assert isinstance(classified, dict)
    pending = classified["pending"]
    waiting = classified["waiting_owner"]
    replied = classified["replied"]

    assert res["skipped_count"] == 2, f"expected 2 skipped, got {res['skipped_count']}"
    assert len(pending) == 1, f"expected 1 pending, got {len(pending)}"
    assert len(waiting) == 1, f"expected 1 waiting_owner, got {len(waiting)}"
    assert len(replied) == 2, f"expected 2 replied, got {len(replied)}"

    p0 = pending[0]
    assert p0.entry.author == "t10"
    assert p0.deadline is not None and p0.deadline.label == "12/14 晚上"
    assert "secret123" not in redact_path(p0.entry.raw_path)
    assert "abc123" not in make_summary(p0.entry)
    assert waiting[0].entry.dt.hour == 2 and waiting[0].entry.dt.minute == 5

    return {
        "ok": True,
        "self_test": "PASS",
        "entries_count": res["entries_count"],
        "skipped_count": res["skipped_count"],
        "pending_count": len(pending),
        "waiting_owner_count": len(waiting),
        "replied_count": len(replied),
    }


# ---------------------------------------------------------------------------
# Read-only repo checks (jcv.prod-check/v1)
# ---------------------------------------------------------------------------

def _prod_text(text: str) -> str:
    """Redact before shortening. Keep each result on one printable line."""
    # Headers may contain several space- or semicolon-separated credentials.
    text = re.sub(
        r"""(?i)(authorization|cookie|credentials?)["']?[ \t]*[:=：＝][^\r\n]*""",
        r"\1 [REDACTED]", text,
    )
    # Match key suffixes so access_token and accessToken are both covered.
    # Consume escaped quotes before applying the inbox redactor.
    text = re.sub(
        r"""(?i)(token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|bearer|session(?:[_-]?id)?)["']?\s*[:=：＝]\s*"""
        r"""(?:"(?:[^"\\]|\\.)*(?:"|$)|'(?:[^'\\]|\\.)*(?:'|$)|[^\s｜,;，；）)]+)""",
        r"\1=[REDACTED]", text, flags=re.DOTALL,
    )
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [REDACTED]", text)
    try:
        text = redact_text(text)
    except ValueError:  # malformed URL
        return "[REDACTED]"
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return " ".join(text.encode("utf-8", "replace").decode().split())


def _reject_constant(value: str) -> None:
    # Python accepts NaN and Infinity by default, but JSON does not.
    raise ValueError("invalid JSON constant")


def _validate_paused(paused: object) -> dict:
    if not isinstance(paused, dict) or set(paused) != {"items", "reason", "until"}:
        raise ValueError
    items, reason, until = paused["items"], paused["reason"], paused["until"]
    if (
        not isinstance(items, list)
        or not items
        or not all(isinstance(item_id, str) and item_id.strip() for item_id in items)
    ):
        raise ValueError
    if not isinstance(reason, str) or not reason.strip() or not _prod_text(reason):
        raise ValueError
    if until is not None:
        if not isinstance(until, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", until):
            raise ValueError
        date.fromisoformat(until)
    return {"items": items, "reason": _prod_text(reason), "until": until}


def _read_prod_config(path: Path) -> list[dict]:
    config = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    if not isinstance(config, dict) or config.get("schema") != "jcv.ha-pending.prod-checks/v1":
        raise ValueError
    repos = config.get("repos")
    if not isinstance(repos, list) or not repos:
        raise ValueError
    seen = set()
    for entry in repos:
        if not isinstance(entry, dict) or "argv" not in entry:
            raise ValueError
        repo, argv = entry.get("repo"), entry["argv"]
        if not isinstance(repo, str) or not repo.strip() or repo in seen:
            raise ValueError
        seen.add(repo)
        if argv is not None and (
            not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv)
        ):
            raise ValueError
        if "paused" in entry:
            entry["paused"] = _validate_paused(entry["paused"])
    return repos


def _capture_prod_output(proc: subprocess.Popen, deadline: float) -> tuple[bytes, str]:
    # Drain both pipes together. Do not reap the leader while a descendant
    # might still hold a pipe open: its process group must remain addressable.
    stdout = bytearray()
    stderr = bytearray()
    truncated = False
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        selector.register(proc.stderr, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            for key, _ in selector.select(remaining):
                is_output = key.fileobj is proc.stdout
                # One extra byte distinguishes overflow from EOF at exactly 64 KiB.
                size = PROD_STDOUT_LIMIT + 1 - len(stdout) if is_output else 8192
                chunk = os.read(key.fd, size)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif is_output:
                    if len(stdout) + len(chunk) > PROD_STDOUT_LIMIT:
                        raise ValueError("stdout 超過 64 KiB")
                    stdout.extend(chunk)
                else:
                    stderr.extend(chunk)
                    # Keep enough context to redact before taking the last 200 characters.
                    if len(stderr) > 65536:
                        del stderr[:-32768]
                        truncated = True
    proc.wait(timeout=max(0, deadline - time.monotonic()))
    diagnostic = stderr.decode("utf-8", "replace")
    if truncated:
        # Never expose the remainder of a header or quoted value whose key
        # was discarded. Redact the entire partial line.
        diagnostic = "[REDACTED]\n" + diagnostic.partition("\n")[2]
    return bytes(stdout), _prod_text(diagnostic)[-200:]


def _run_prod_command(argv: list[str], deadline: float) -> bytes:
    if not os.path.isabs(argv[0]):
        raise ValueError("執行檔須為絕對路徑")
    if not os.path.isfile(argv[0]):
        raise ValueError("找不到執行檔")
    env = {
        "HOME": str(Path.home()), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "TZ": "Asia/Taipei", "LANG": "en_US.UTF-8",
    }
    with subprocess.Popen(
        argv, shell=False, cwd="/", env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        try:
            output, tail = _capture_prod_output(proc, deadline)
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if proc.returncode:
            reason = f"結束碼 {proc.returncode}"
            if tail:
                reason += "：" + tail[-(199 - len(reason)):]
            raise ValueError(reason)
        return output


def _prod_date(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?", value
    ):
        return False
    try:
        # Python 3.9 accepts only 3 or 6 fractional digits. Normalize for
        # validation only, keeping the original precision in both reports.
        normalized = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), value)
        datetime.fromisoformat(normalized.removesuffix("Z"))
        return True
    except ValueError:
        return False


def _parse_prod_output(output: bytes, repo: str) -> list[dict]:
    try:
        data = json.loads(output.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("stdout 不是有效的 UTF-8 JSON 物件") from None
    if not isinstance(data, dict):
        raise ValueError("stdout 不是 JSON 物件")
    if data.get("schema") != "jcv.prod-check/v1":
        raise ValueError("schema 不符")
    if data.get("repo") != repo:
        raise ValueError("repo 名稱不符")
    if not _prod_date(data.get("checked_at")):
        raise ValueError("checked_at 缺漏或格式錯誤")
    if not isinstance(data.get("items"), list):
        raise ValueError("items 不是陣列")
    if not data["items"]:
        raise ValueError("items 為空，沒有檢查項目")

    items = []
    seen = set()
    fields = ("id", "name", "status", "latest", "expected", "detail")
    for raw in data["items"]:
        if not isinstance(raw, dict) or not all(field in raw for field in fields):
            raise ValueError("item 缺少必要欄位")
        item = {field: raw[field] for field in fields}
        if not all(isinstance(item[k], str) for k in ("id", "name", "status", "detail")):
            raise ValueError("item 欄位型別錯誤")
        if item["status"] not in PROD_STATUS:
            raise ValueError("item status 不符")
        if not re.fullmatch(r"[a-z0-9-]{1,40}", item["id"]) or item["id"] in seen:
            raise ValueError("item id 格式錯誤或重複")
        seen.add(item["id"])
        if not item["name"].strip() or len(item["name"]) > 30:
            raise ValueError("item name 格式錯誤")
        for key in ("latest", "expected"):
            if item[key] is not None and not _prod_date(item[key]):
                raise ValueError(f"item {key} 格式錯誤")
        item["name"] = _prod_text(item["name"])
        item["detail"] = _prod_text(item["detail"])[:200]
        items.append(item)
    return items


PODCAST_GRID = Path("~/Library/Logs/jiucai-disk-watch/grid.json")
PODCAST_SHADOW_INDEX = Path(
    "/Volumes/JCV-Projects/runtime/jcv-podcast/podcast/data/strategy-evaluation/research-mainline-shadow-index.json"
)
PODCAST_PRE_BROADCAST_CELLS = frozenset(
    str(i) for i in (*range(1, 10), 12, 13, 14, 19, 20)
)
# Cells 11, 15, 16, 17, 18 are post-broadcast (never suppressed).
# Cell 10 is suppressed only when handled in PODCAST_SHADOW_INDEX.
GRID_STATUS = {"missing": "缺產出", "late": "逾期", "not_due": "未到期", "undefined": "待判定"}
GRID_WAITING = ("not_due", "undefined")
REQUIRED_GRID_CELLS = frozenset(str(i) for i in range(1, 19))


def _is_non_negative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_episode_aired(row: dict, cells: dict, today: date) -> bool:
    raw_air = row.get("air_date")
    if not isinstance(raw_air, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_air):
        return False
    try:
        air_date = date.fromisoformat(raw_air)
    except ValueError:
        return False
    return air_date < today and cells["15"]["status"] == "ok"


def _load_shadow_index_handled(path: Path) -> dict[str, str]:
    """Return {episode: reason} for episodes handled in the shadow index.

    Fail closed (return {}) on any missing, symlinked, oversized, or malformed index.
    """
    try:
        resolved_path = path.expanduser()
        if (
            resolved_path.is_symlink()
            or not resolved_path.is_file()
            or resolved_path.stat().st_size > 16 * 1024 * 1024
        ):
            return {}
        data = json.loads(resolved_path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
        if not isinstance(data, dict) or data.get("contract_version") != "research-mainline-shadow-index-v1":
            return {}
        entries = data.get("entries")
        reviews = data.get("reviews")
        corrections = data.get("owner_corrections", [])
        if not isinstance(entries, list) or not isinstance(reviews, list) or not isinstance(corrections, list):
            return {}

        ep_seq: dict[str, int] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                return {}
            ep = entry.get("episode")
            seq = entry.get("sequence")
            if not isinstance(ep, str) or not re.fullmatch(r"ep[1-9][0-9]*", ep):
                return {}
            if not _is_non_negative_int(seq):
                return {}
            if ep in ep_seq and ep_seq[ep] != seq:
                return {}
            ep_seq[ep] = seq

        review_ranges: list[tuple[int, int]] = []
        for rev in reviews:
            if not isinstance(rev, dict) or "review_ref" not in rev:
                return {}
            start = rev.get("start_sequence")
            end = rev.get("end_sequence")
            if not _is_non_negative_int(start) or not _is_non_negative_int(end) or start > end:
                return {}
            ref = rev["review_ref"]
            if ref is None:
                continue
            if (
                not isinstance(ref, dict)
                or not isinstance(ref.get("path"), str)
                or not ref["path"].strip()
                or not isinstance(ref.get("sha256"), str)
                or not ref["sha256"].strip()
            ):
                return {}
            review_ranges.append((start, end))

        corrected_eps: set[str] = set()
        conflicting_eps: set[str] = set()
        for corr in corrections:
            if not isinstance(corr, dict):
                return {}
            ep = corr.get("episode")
            corr_seq = corr.get("sequence")
            if not isinstance(ep, str) or not re.fullmatch(r"ep[1-9][0-9]*", ep):
                return {}
            if not _is_non_negative_int(corr_seq):
                return {}
            if ep not in ep_seq:
                continue
            if corr_seq != ep_seq[ep]:
                conflicting_eps.add(ep)
                continue
            corrected_eps.add(ep)

        handled: dict[str, str] = {}
        for ep, seq in ep_seq.items():
            if ep in conflicting_eps:
                continue
            if any(start <= seq <= end for start, end in review_ranges):
                handled[ep] = "shadow_review"
        for ep in corrected_eps:
            if ep in conflicting_eps:
                continue
            handled[ep] = "shadow_owner_correction"
        return handled
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {}


def _podcast_suppress_reason(
    ep: str,
    index: str,
    cell: dict,
    *,
    aired: bool,
    shadow_handled: dict[str, str],
) -> str | None:
    if cell["status"] == "ok":
        return None
    if cell.get("read_error") or cell.get("check_error"):
        return None
    if index in PODCAST_PRE_BROADCAST_CELLS:
        return "aired_pre_broadcast" if aired else None
    if index == "10":
        return shadow_handled.get(ep)
    return None


def _podcast_items():
    """A failed/stale snapshot must not leave only green schedule checks."""
    path = PODCAST_GRID.expanduser()
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError
        grid = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
        if grid["schema"] != "jcv.podcast-grid/v1" or not grid["episodes"]:
            raise ValueError
        checked = datetime.fromisoformat(grid["checked_at"])
        now = datetime.now(TZ_TAIPEI)
        age = now - checked
        if not timedelta(0) <= age <= timedelta(minutes=45):
            raise ValueError
        today = now.date()
        shadow_handled = _load_shadow_index_handled(PODCAST_SHADOW_INDEX)
        items = []
        for ep, row in grid["episodes"].items():
            cells = row["cells"]
            if (not re.fullmatch(r"ep[1-9][0-9]*", ep)
                    or not isinstance(cells, dict)
                    or not REQUIRED_GRID_CELLS.issubset(cells)
                    or not all(re.fullmatch(r"[1-9][0-9]*", k) for k in cells)):
                raise ValueError
            aired = _is_episode_aired(row, cells, today)
            for index, cell in cells.items():
                status = cell["status"]
                if status == "not_applicable":
                    continue
                if status != "ok" and status not in GRID_STATUS:
                    raise ValueError
                for key in ("produced_at", "deadline"):
                    if cell[key] is not None and not _prod_date(cell[key]):
                        raise ValueError
                if status in ("ok", "late") and not (cell["produced_at"] and cell["deadline"]):
                    raise ValueError
                item = {
                    "id": f"grid-{ep}-{index}", "name": f"{ep.upper()} {_prod_text(cell['name'])[:40]}",
                    "status": status, "latest": cell["produced_at"], "expected": cell["deadline"],
                    "detail": _prod_text(cell.get("current", cell)["path"] + " " + (cell["reason"] or ""))[:200],
                }
                suppress_reason = _podcast_suppress_reason(
                    ep, index, cell, aired=aired, shadow_handled=shadow_handled
                )
                if suppress_reason is not None:
                    item["suppressed_reason"] = suppress_reason
                items.append(item)
        if not items:
            raise ValueError
        if grid.get("errors"):
            reasons = "、".join(list(grid["errors"].values())[:5])
            items.append(dict(id="grid-error", name="Podcast 產出驗收", status="read_error", latest=None,
                              expected=None, detail=_prod_text(reasons)[:200]))
        unregistered = grid.get("unregistered_today")
        if unregistered is not None:
            if not isinstance(unregistered, str) or not unregistered.strip():
                raise ValueError
            day_str = unregistered.strip()
            items.append(dict(
                id="grid-unregistered",
                name="Podcast 登記表漏登",
                status="missing",
                latest=None,
                expected=day_str if _prod_date(day_str) else None,
                detail=_prod_text(f"{day_str} 今天沒有登記集數；停播請登記成 cancelled，並保留 air_date")[:200],
            ))
        return items
    except (ValueError, TypeError, AttributeError, KeyError, OSError, RecursionError):
        return [dict(id="grid-error", name="Podcast 產出驗收", status="read_error", latest=None,
                     expected=None, detail="grid.json 讀不到、內容錯誤或超過 45 分鐘未更新")]


def _with_podcast_grid(items):
    # These upstream composite checks are superseded by episode-specific evidence.
    replaced = {"research-brief", "weekly-scorecard", "postrecord", "biaotai-preview"}
    schedules = {"drive-receive", "postclose", "recording-preflight", "release"}
    kept = []
    for item in items:
        if item["id"] in replaced:
            continue
        if item["id"] in schedules:
            item["name"] = "排程有沒有跑：" + item["name"]
        kept.append(item)
    return kept + _podcast_items()


def _parse_utc_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), text)
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ_TAIPEI)
    except (ValueError, OverflowError):
        return None


def _infer_fix_date(entry_dt: datetime, month: int, day: int) -> date | None:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    base_date = entry_dt.astimezone(TZ_TAIPEI).date()
    year = base_date.year
    candidate: date | None = None
    try:
        candidate = date(year, month, day)
    except ValueError:
        for alt_year in (year + 1, year - 1):
            try:
                alt = date(alt_year, month, day)
                if abs((alt - base_date).days) <= 185:
                    return alt
            except ValueError:
                continue
        return None
    if (base_date - candidate).days > 180:
        try:
            candidate = date(year + 1, month, day)
        except ValueError:
            return None
    elif (candidate - base_date).days > 180:
        try:
            candidate = date(year - 1, month, day)
        except ValueError:
            return None
    return candidate


def _parse_fix_date_match(match: re.Match[str], entry_dt: datetime) -> tuple[date, str] | None:
    y = match.group("y")
    if y is not None:
        year, month, day = int(y), int(match.group("ym")), int(match.group("yd"))
        try:
            return date(year, month, day), f"{year:04d}-{month:02d}-{day:02d}"
        except ValueError:
            return None
    month, day = int(match.group("m")), int(match.group("d"))
    candidate = _infer_fix_date(entry_dt, month, day)
    if candidate is None:
        return None
    return candidate, f"{month}/{day}"


def _extract_schedule_directive_from_slice(
    segment: str,
    entry_dt: datetime,
) -> tuple[str, tuple[date, str] | None] | None:
    events: list[tuple[int, str, tuple[date, str] | None]] = []
    for pattern in (FIX_DATE_PREFIX_RE, FIX_DATE_SUFFIX_RE):
        for match in pattern.finditer(segment):
            parsed = _parse_fix_date_match(match, entry_dt)
            if parsed is not None:
                events.append((match.end(), "date", parsed))
    for match in FIX_CANCEL_RE.finditer(segment):
        events.append((match.end(), "cancel", None))
    if not events:
        return None
    events.sort(key=lambda item: item[0])
    _, kind, payload = events[-1]
    return kind, payload


def _extract_schedule_directive_for_key(
    body: str,
    key_re: re.Pattern[str],
    entry_dt: datetime,
    other_keys: tuple[str, ...] = (),
) -> tuple[str, tuple[date, str] | None] | None:
    cleaned = URL_RE.sub(" ", body)
    raw_spans = [m.span() for m in OTHER_ALERT_KEY_RE.finditer(cleaned)]
    raw_spans.extend(m.span() for m in key_re.finditer(cleaned))
    for ok in other_keys:
        if not ok:
            continue
        ok_re = re.compile(rf"(?<![A-Za-z0-9:._-]){re.escape(ok)}(?![A-Za-z0-9:._-])")
        raw_spans.extend(m.span() for m in ok_re.finditer(cleaned))
    if not raw_spans:
        return None
    # Sort by start ascending, longer span first, then deduplicate overlaps.
    raw_spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    key_spans: list[tuple[int, int]] = []
    for start, end in raw_spans:
        if key_spans and start < key_spans[-1][1]:
            continue
        key_spans.append((start, end))

    match_indices = [i for i, (s, e) in enumerate(key_spans) if key_re.fullmatch(cleaned[s:e])]
    for idx in reversed(match_indices):
        end_idx = idx
        while end_idx + 1 < len(key_spans) and re.fullmatch(
            r"\s*、\s*", cleaned[key_spans[end_idx][1] : key_spans[end_idx + 1][0]]
        ):
            end_idx += 1
        slice_start = key_spans[end_idx][1]
        slice_end = key_spans[end_idx + 1][0] if end_idx + 1 < len(key_spans) else len(cleaned)
        directive = _extract_schedule_directive_from_slice(cleaned[slice_start:slice_end], entry_dt)
        if directive is not None:
            return directive
    return None


def _collect_inbox_schedule_lines(
    raw_lines: list[str],
    entries: list[InboxEntry],
    now_dt: datetime,
) -> list[tuple[datetime, int, str]]:
    cutoff = now_dt - PROD_WATCH_INBOX_WINDOW
    upper = now_dt + timedelta(hours=1)
    lines: list[tuple[datetime, int, str]] = []
    seen_line_nos: set[int] = set()
    for entry in entries:
        seen_line_nos.add(entry.line_no)
        if entry.is_ignored_author or entry.dt < cutoff or entry.dt > upper:
            continue
        # Never include last_col (reply deadline column) for fix-date matching.
        body = f"{entry.raw_path}｜{entry.content}"
        lines.append((entry.dt, entry.line_no, body))
    for line_no, raw_line in enumerate(raw_lines, 1):
        if line_no in seen_line_nos:
            continue
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or re.match(r"^\d+\.\s", stripped):
            continue
        if not stripped.startswith("- ") and "｜" not in stripped:
            continue
        body_raw = stripped[2:].strip() if stripped.startswith("- ") else stripped
        cols = [c.strip() for c in body_raw.split("｜")]
        if not cols:
            continue
        parsed = parse_timestamp(cols[0], now_dt=now_dt)
        if parsed is None or parsed.dt < cutoff or parsed.dt > upper:
            continue
        if len(cols) >= 2 and is_ignored_non_ha_author(cols[1]):
            continue
        if len(cols) >= 5:
            body = "｜".join(cols[2:-1])
        elif len(cols) >= 3:
            body = "｜".join(cols[2:])
        else:
            body = cols[1] if len(cols) == 2 else ""
        lines.append((parsed.dt, line_no, body))
    lines.sort(key=lambda item: (item[0], item[1]))
    return lines


def _load_prod_watch_alerts_inner(
    state_path: Path,
    schedule_lines: list[tuple[datetime, int, str]],
    now_dt: datetime,
) -> dict:
    path = state_path.expanduser()
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            return {
                "error": "prod-watch-state.json 讀不到或不是一般檔案",
                "urgent": [],
                "scheduled": [],
            }
        data = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, ValueError, RecursionError):
        return {
            "error": "prod-watch-state.json 讀不到或格式錯誤",
            "urgent": [],
            "scheduled": [],
        }
    if (
        not isinstance(data, dict)
        or data.get("schema") != "jcv.prod-watch-state/v1"
        or not isinstance(data.get("active_issues"), dict)
    ):
        return {
            "error": "prod-watch-state.json 讀不到或格式錯誤",
            "urgent": [],
            "scheduled": [],
        }

    today = now_dt.astimezone(TZ_TAIPEI).date()
    urgent: list[tuple[tuple[int, datetime, str], dict]] = []
    scheduled: list[tuple[tuple[date, datetime, str], dict]] = []
    invalid_ts = datetime.max.replace(tzinfo=TZ_TAIPEI)

    for key, info in data["active_issues"].items():
        if not isinstance(key, str) or not key.strip() or not isinstance(info, dict):
            key_label = _prod_text(str(key))[:80] if isinstance(key, str) else "（無效鍵）"
            urgent.append((
                (2, invalid_ts, key_label),
                {
                    "key": key_label,
                    "status": "invalid_entry",
                    "days": 0,
                    "first_seen_utc": None,
                    "summary": "active_issues 項目不是物件",
                    "scheduled_date": None,
                    "scheduled_label": None,
                },
            ))
            continue
        safe_key = _prod_text(key)[:120]
        try:
            first_seen = _parse_utc_iso(info.get("first_seen_utc"))
            if first_seen is None:
                urgent.append((
                    (2, invalid_ts, safe_key),
                    {
                        "key": safe_key,
                        "status": "invalid_entry",
                        "days": 0,
                        "first_seen_utc": None,
                        "summary": "缺少有效的 first_seen_utc",
                        "scheduled_date": None,
                        "scheduled_label": None,
                    },
                ))
                continue
            if first_seen > now_dt + PROD_WATCH_FUTURE_SKEW:
                urgent.append((
                    (2, invalid_ts, safe_key),
                    {
                        "key": safe_key,
                        "status": "invalid_entry",
                        "days": 0,
                        "first_seen_utc": None,
                        "summary": "first_seen_utc 位於未來時間",
                        "scheduled_date": None,
                        "scheduled_label": None,
                    },
                ))
                continue
            age = now_dt - first_seen
            if age <= PROD_WATCH_ALERT_AGE:
                continue
            days = max(2, age.days + (1 if (age.seconds or age.microseconds) else 0))
            raw_summary = info.get("last_summary")
            summary = (
                _prod_text(raw_summary)[:200]
                if isinstance(raw_summary, str) and raw_summary.strip()
                else "（無摘要）"
            )
            key_re = re.compile(rf"(?<![A-Za-z0-9:._-]){re.escape(key)}(?![A-Za-z0-9:._-])")
            other_keys = tuple(k for k in data["active_issues"] if isinstance(k, str) and k != key)
            found_fix: tuple[date, str] | None = None
            for line_dt, _line_no, body in reversed(schedule_lines):
                if not key_re.search(body):
                    continue
                directive = _extract_schedule_directive_for_key(body, key_re, line_dt, other_keys=other_keys)
                if directive is None:
                    continue
                if directive[0] == "cancel":
                    found_fix = None
                    break
                found_fix = directive[1]
                break
            if found_fix is None:
                urgent.append((
                    (1, first_seen, safe_key),
                    {
                        "key": safe_key,
                        "status": "unscheduled",
                        "days": days,
                        "first_seen_utc": first_seen.isoformat(),
                        "summary": summary,
                        "scheduled_date": None,
                        "scheduled_label": None,
                    },
                ))
            else:
                fix_date, fix_label = found_fix
                entry = {
                    "key": safe_key,
                    "days": days,
                    "first_seen_utc": first_seen.isoformat(),
                    "summary": summary,
                    "scheduled_date": fix_date.isoformat(),
                    "scheduled_label": fix_label,
                }
                if today <= fix_date:
                    entry["status"] = "scheduled"
                    scheduled.append(((fix_date, first_seen, safe_key), entry))
                else:
                    entry["status"] = "overdue"
                    urgent.append(((0, first_seen, safe_key), entry))
        except (ValueError, TypeError, OverflowError):
            urgent.append((
                (2, invalid_ts, safe_key),
                {
                    "key": safe_key,
                    "status": "invalid_entry",
                    "days": 0,
                    "first_seen_utc": None,
                    "summary": "active_issues 項目解析失敗",
                    "scheduled_date": None,
                    "scheduled_label": None,
                },
            ))

    urgent.sort(key=lambda pair: pair[0])
    scheduled.sort(key=lambda pair: pair[0])
    return {
        "error": None,
        "urgent": [entry for _k, entry in urgent],
        "scheduled": [entry for _k, entry in scheduled],
    }


def load_prod_watch_alerts(
    state_path: Path,
    schedule_lines: list[tuple[datetime, int, str]],
    now_dt: datetime,
) -> dict:
    try:
        return _load_prod_watch_alerts_inner(state_path, schedule_lines, now_dt)
    except Exception:
        return {
            "error": "prod-watch-state.json 解析異常",
            "urgent": [],
            "scheduled": [],
        }


def run_prod_checks(
    path: Path,
    *,
    watch_state_path: Path | None = None,
    schedule_lines: list[tuple[datetime, int, str]] | tuple[tuple[datetime, int, str], ...] = (),
    now_dt: datetime | None = None,
) -> dict:
    watch_alerts = load_prod_watch_alerts(
        watch_state_path or DEFAULT_PROD_WATCH_STATE,
        list(schedule_lines),
        now_dt or datetime.now(TZ_TAIPEI),
    )
    watch_urgent = len(watch_alerts["urgent"]) + (1 if watch_alerts["error"] else 0)
    try:
        repos = _read_prod_config(path)
    except (ValueError, OSError, RecursionError):
        return {
            "error": "正式機檢查設定讀不到",
            "repos": [],
            "total": 1 + watch_urgent,
            "abnormal": 1 + watch_urgent,
            "prod_watch_alerts": watch_alerts,
        }

    deadline = time.monotonic() + PROD_TOTAL_TIMEOUT
    results = []
    for entry in repos:
        repo, argv = entry["repo"], entry["argv"]
        start = time.monotonic()
        items = []
        reason = None
        if argv is None:
            status = "not_provided"
        elif start >= deadline:
            status, reason = "skipped", "未執行（總時間用完）"
        else:
            status = "failed"
            try:
                output = _run_prod_command(argv, min(deadline, start + PROD_TIMEOUT))
                items = _parse_prod_output(output, repo)
                status = "ok"
            except (TimeoutError, subprocess.TimeoutExpired):
                reason = "逾時"
            except (OSError, subprocess.SubprocessError):
                reason = "無法執行檢查程式"
            except ValueError as exc:
                reason = _prod_text(str(exc))[:200]
        if repo == "jcv-podcast" and argv is not None:
            items = _with_podcast_grid(items)
        paused_cfg = entry.get("paused")
        paused_id_set = set(paused_cfg["items"]) if paused_cfg else set()
        paused_ids = [item["id"] for item in items if item["id"] in paused_id_set]
        seen_paused: set[str] = set()
        dup_paused_id = None
        for item_id in paused_ids:
            if item_id in seen_paused:
                dup_paused_id = item_id
                break
            seen_paused.add(item_id)
        if dup_paused_id is not None:
            status = "failed"
            reason = f"暫停的項目 id 重複：{dup_paused_id}"
            paused_ids = []
            paused_id_set = set()
        suppressed_items = []
        active_items = []
        for item in items:
            if item["id"] in paused_id_set:
                continue
            sup_reason = item.get("suppressed_reason")
            if sup_reason:
                m = re.fullmatch(r"grid-(ep[1-9][0-9]*)-([1-9][0-9]*)", item["id"])
                suppressed_items.append({
                    "id": item["id"],
                    "episode": m.group(1) if m else None,
                    "cell": m.group(2) if m else None,
                    "name": item["name"],
                    "status": item["status"],
                    "reason": sup_reason,
                })
                continue
            active_items.append(item)
        waiting = sum(item["status"] in GRID_WAITING for item in active_items)
        abnormal = sum(item["status"] != "ok" for item in active_items) - waiting
        if status == "ok":
            status = "abnormal" if abnormal else "pending" if waiting else "ok"
        repo_result = {
            "repo": _prod_text(repo), "status": status,
            "total": len(items), "abnormal": abnormal, "items": items,
            "paused": paused_ids, "suppressed": suppressed_items, "reason": reason,
        }
        if paused_ids:
            repo_result["paused_reason"] = paused_cfg["reason"]
            repo_result["paused_until"] = paused_cfg["until"]
        results.append(repo_result)
    return {
        "repos": results,
        "total": sum(r["total"] for r in results) + watch_urgent,
        "abnormal": sum(r["abnormal"] for r in results) + watch_urgent,
        "prod_watch_alerts": watch_alerts,
    }


def format_prod_checks(report: dict) -> str:
    total, abnormal = report["total"], report["abnormal"]
    watch = report.get("prod_watch_alerts") or {"error": None, "urgent": [], "scheduled": []}
    failures = []
    missing = []
    paused_lines = []
    paused_count = 0
    suppressed_count = 0
    suppressed_ep_counts: dict[str, int] = {}
    lines = ["## 正式機異常"]
    waiting = 0
    if watch.get("error"):
        lines.append(f"prod-watch｜告警狀態檔｜讀不到｜{watch['error']}")
    for alert in watch.get("urgent", []):
        if alert["status"] == "overdue":
            lines.append(
                f"prod-watch｜{alert['key']}｜過期未修（原訂 {alert['scheduled_label']}）｜"
                f"第 {alert['days']} 天｜{alert['summary']}"
            )
        elif alert["status"] == "unscheduled":
            lines.append(
                f"prod-watch｜{alert['key']}｜第 {alert['days']} 天｜{alert['summary']}"
            )
        else:
            lines.append(f"prod-watch｜{alert['key']}｜格式錯誤｜{alert['summary']}")
    if report.get("error"):
        lines.append(report["error"])
    for result in report["repos"]:
        repo = result["repo"]
        paused_id_set = set(result.get("paused") or ())
        suppressed_list = result.get("suppressed") or ()
        suppressed_id_set = {entry["id"] for entry in suppressed_list}
        suppressed_count += len(suppressed_list)
        for entry in suppressed_list:
            ep = entry.get("episode")
            if isinstance(ep, str) and ep:
                suppressed_ep_counts[ep] = suppressed_ep_counts.get(ep, 0) + 1
        paused_names = [
            item["name"] for item in result["items"] if item["id"] in paused_id_set
        ]
        if paused_names:
            paused_count += len(paused_names)
            paused_until = result.get("paused_until")
            until_part = f"；到 {paused_until}" if paused_until is not None else ""
            paused_lines.append(
                f"已暫停 {len(paused_names)} 項（{result['paused_reason']}{until_part}）："
                f"{repo}｜{'、'.join(paused_names)}"
            )
        for item in result["items"]:
            if item["id"] in paused_id_set or item["id"] in suppressed_id_set:
                continue
            if item["status"] != "ok":
                waiting += int(item["status"] in GRID_WAITING)
                label = GRID_STATUS.get(item["status"]) or PROD_STATUS[item["status"]]
                lines.append(
                    f"{repo}｜{item['name']}｜{label}｜"
                    f"最新 {item['latest'] or '—'}／應為 {item['expected'] or '—'}｜{item['detail']}"
                )
        if result["status"] == "not_provided":
            missing.append(f"{repo} 尚未提供檢查")
        elif result["status"] in ("failed", "skipped"):
            failures.append(f"{repo} 檢查失敗：{result['reason']}")
    suppressed_line = None
    if suppressed_ep_counts:
        def _ep_sort_key(ep_key: str) -> tuple[int, int | str]:
            if re.fullmatch(r"ep[1-9][0-9]*", ep_key):
                return (0, int(ep_key[2:]))
            return (1, ep_key)

        parts = [
            f"{ep_key.upper()} {suppressed_ep_counts[ep_key]} 項"
            for ep_key in sorted(suppressed_ep_counts, key=_ep_sort_key)
        ]
        suppressed_line = f"已播完、當時有缺，不用補：{'、'.join(parts)}"
    scheduled = watch.get("scheduled", [])
    if not abnormal and not waiting and not failures and not missing and not scheduled and not watch.get("error"):
        tail_lines = [*paused_lines]
        if suppressed_line:
            tail_lines.append(suppressed_line)
        if tail_lines:
            return "\n".join([f"正式機 {total - paused_count - suppressed_count} 項全部正常", *tail_lines])
        return f"正式機 {total} 項全部正常"
    lines.extend(failures)
    lines.extend(missing)
    if scheduled:
        lines.append("### 已排期")
        for alert in scheduled:
            lines.append(
                f"prod-watch｜{alert['key']}｜已排期（{alert['scheduled_label']}）｜"
                f"第 {alert['days']} 天｜{alert['summary']}"
            )
    lines.extend(paused_lines)
    lines.append(
        f"正式機 {total} 項：異常 {abnormal}、正常 {total - abnormal - waiting - paused_count - suppressed_count}；"
        + (f"待判定 {waiting}；" if waiting else "")
        + (f"已暫停 {paused_count}；" if paused_count else "")
        + (f"不用補 {suppressed_count}；" if suppressed_count else "")
        + (f"已排期 {len(scheduled)}；" if scheduled else "")
        + f"檢查失敗 {len(failures)} 個 repo、尚未提供 {len(missing)} 個 repo"
    )
    if suppressed_line:
        lines.append(suppressed_line)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only HA-inbox pending rulings lister (stdlib only)"
    )
    parser.add_argument(
        "--inbox",
        default=str(DEFAULT_INBOX_PATH),
        help=f"Path to HA-inbox markdown file (default: {DEFAULT_INBOX_PATH})",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="Override current time (ISO-8601, e.g. 2026-12-12T12:05:00+08:00)",
    )
    parser.add_argument(
        "--since",
        default=None,
        help="Only inspect entries on or after YYYY-MM-DD (Asia/Taipei)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in synthetic fixture self-test (does not read HA-inbox.md)",
    )
    parser.add_argument("--prod-checks", type=Path, default=DEFAULT_PROD_CHECKS,
                        help=f"Repo check configuration (default: {DEFAULT_PROD_CHECKS})")
    parser.add_argument("--prod-watch-state", type=Path, default=DEFAULT_PROD_WATCH_STATE,
                        help=f"prod-watch state JSON path (default: {DEFAULT_PROD_WATCH_STATE})")
    parser.add_argument("--no-prod-checks", action="store_true", help="Skip repo checks entirely")
    args = parser.parse_args(argv)

    if args.self_test:
        try:
            result = run_self_test()
        except AssertionError as exc:
            print(
                json.dumps({"ok": False, "self_test": "FAIL", "error": str(exc)}, ensure_ascii=False),
                file=sys.stderr,
            )
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0

    now_dt = _parse_iso_now(args.now) if args.now else datetime.now(TZ_TAIPEI)
    since_dt = _parse_since(args.since) if args.since else None
    inbox_path = Path(args.inbox)
    if not inbox_path.is_file():
        print(f"ERROR: inbox file not found: {inbox_path}", file=sys.stderr)
        return 2

    res = analyze_inbox(inbox_path, now_dt=now_dt, since_dt=since_dt)
    classified = res["classified"]
    assert isinstance(classified, dict)

    if args.no_prod_checks:
        prod_checks = None
    else:
        schedule_lines = _collect_inbox_schedule_lines(res["raw_lines"], res["entries"], now_dt)
        prod_checks = run_prod_checks(
            args.prod_checks,
            watch_state_path=args.prod_watch_state,
            schedule_lines=schedule_lines,
            now_dt=now_dt,
        )
    if args.json:
        payload = {
            "ok": True,
            "inbox": str(inbox_path),
            "now": now_dt.isoformat(timespec="minutes"),
            "since": args.since,
            "entries_count": res["entries_count"],
            "skipped_count": res["skipped_count"],
            "pending": [_serialize_item(it, now_dt) for it in classified["pending"]],
            "waiting_owner": [_serialize_item(it, now_dt) for it in classified["waiting_owner"]],
            "replied_count": len(classified["replied"]),
            "format_errors": [_serialize_item(it, now_dt) for it in classified["format_errors"]],
        }
        if prod_checks is not None:
            payload["prod_checks"] = prod_checks
        if classified.get("unmatched_replies"):
            payload["unmatched_replies"] = [
                {
                    "line_no": ha.line_no,
                    "time": ha.dt.strftime("%Y-%m-%d %H:%M"),
                    "path": redact_path(ha.raw_path),
                    "summary": redact_text(ha.content)[:60],
                }
                for ha in classified["unmatched_replies"]
            ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if prod_checks is not None:
        print(format_prod_checks(prod_checks), end="\n\n")
    print(
        format_report(
            classified,
            now_dt=now_dt,
            skipped_count=int(res["skipped_count"]),
            inbox_path=inbox_path,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
