#!/usr/bin/env python3
"""mac-mini automatic podcast transcription job (Firstory RSS -> faster-whisper -> Drive Inbox).

Replaces the legacy MacBook auto-transcript script without SSH or rclone.
Uses Python standard library only (ASR is delegated to asr_worker.py in venv).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

JOBS_ROOT = Path(__file__).resolve().parents[1]
if str(JOBS_ROOT) not in sys.path:
    sys.path.insert(0, str(JOBS_ROOT))

from common.alert import atomic_write_json, load_json_or_default, send_alert
from drive_upload import DriveStop, upload_files_ignore_existing


DEFAULT_FEED_URL = "https://feed.firstory.me/rss/user/cmmlxzdca1gpj01y9fau407u4"
DEFAULT_PODCAST_DIR = "/Volumes/JCV-Projects/runtime/jcv-podcast/podcast"
DEFAULT_STATE_DIR = "/Volumes/JCV-Projects/runtime/jcv-ops/state/auto-transcript"
DEFAULT_ASR_MODEL = "large-v3"
DEFAULT_WHISPER_PYTHON = "/Users/chenkuichen/.whisper-venv/bin/python"
_OPENCC_PY_SCRIPT = (
    "import json, opencc, sys\n"
    "lines = json.loads(sys.stdin.read())\n"
    "try:\n"
    "    cc = opencc.OpenCC('s2twp.json')\n"
    "except Exception:\n"
    "    cc = opencc.OpenCC('s2twp')\n"
    "sys.stdout.write(json.dumps([cc.convert(s) for s in lines], ensure_ascii=False))\n"
)
DEFAULT_PROMPT = (
    "以下是繁體中文的台灣財經節目《韭菜之聲》，主持人奎叔，內容談台股、外資、投信、"
    "八大官股、法人買賣超、族群輪動、誰先表態、選股名單、台積電、輝達、台達電、鴻海、"
    "緯創、技嘉、廣達、日月光、聯發科、加權指數、櫃買、期貨空單。"
)
ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def in_recording_window(now_utc: datetime | None = None) -> bool:
    """Skip Wed/Fri 13:00-22:00 Asia/Taipei to avoid competing with podcast recording."""
    local = (now_utc or datetime.now(timezone.utc)).astimezone(TAIPEI_TZ)
    minutes = local.hour * 60 + local.minute
    return local.weekday() in (2, 4) and 13 * 60 <= minutes < 22 * 60


def _validate_media_url(url: str, *, allow_loopback_http: bool = False) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password or not parsed.hostname:
        raise ValueError("MEDIA_URL_INVALID")
    if parsed.scheme == "https":
        return url
    if allow_loopback_http and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        return url
    raise ValueError("MEDIA_URL_SCHEME_NOT_ALLOWED")


def _fetch_bytes(url: str, *, timeout: int = 60, allow_loopback_http: bool = False, max_bytes: int = 512 * 1024 * 1024) -> bytes:
    _validate_media_url(url, allow_loopback_http=allow_loopback_http)

    class _SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            _validate_media_url(newurl, allow_loopback_http=allow_loopback_http)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(_SafeRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "jcv-macmini-auto-transcript/1.0"})
    chunks = []
    total = 0
    with opener.open(req, timeout=timeout) as resp:
        while chunk := resp.read(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("MEDIA_TOO_LARGE")
            chunks.append(chunk)
    return b"".join(chunks)


def parse_feed_items(rss_bytes: bytes) -> dict[int, dict]:
    root = ET.fromstring(rss_bytes)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS_CHANNEL_MISSING")
    items: dict[int, dict] = {}
    for item in channel.findall("item"):
        ep_text = item.findtext(ITUNES_NS + "episode")
        enclosure = item.find("enclosure")
        if ep_text and ep_text.isdigit() and enclosure is not None and enclosure.get("url"):
            items[int(ep_text)] = {
                "title": (item.findtext("title") or "").strip(),
                "url": enclosure.get("url", "").strip(),
                "pubDate": item.findtext("pubDate") or "",
                "duration": item.findtext(ITUNES_NS + "duration") or "",
            }
    return items


def convert_s2twp(lines: list[str], opencc_bin: str | None = None, *, whisper_python: str = "") -> list[str]:
    if not lines:
        return []
    sanitized = [re.sub(r"[\r\n]+", " ", line) for line in lines]

    if whisper_python and Path(whisper_python).exists():
        proc = subprocess.run(
            [whisper_python, "-B", "-c", _OPENCC_PY_SCRIPT],
            input=json.dumps(sanitized, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OPENCC_PYTHON_FAILED:{proc.returncode}")
        try:
            converted = json.loads(proc.stdout)
        except ValueError:
            raise RuntimeError("OPENCC_PYTHON_INVALID_JSON") from None
        if not isinstance(converted, list) or len(converted) != len(lines) or not all(isinstance(x, str) for x in converted):
            raise RuntimeError("OPENCC_LINE_COUNT_MISMATCH")
        return converted

    if importlib.util.find_spec("opencc") is not None:
        import opencc  # type: ignore

        try:
            cc = opencc.OpenCC("s2twp.json")
        except Exception:
            cc = opencc.OpenCC("s2twp")
        return [cc.convert(s) for s in sanitized]

    if opencc_bin and Path(opencc_bin).exists():
        proc = subprocess.run(
            [opencc_bin, "-c", "s2twp.json"],
            input="\n".join(sanitized) + "\n",
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        out = proc.stdout[:-1] if proc.stdout.endswith("\n") else proc.stdout
        converted = out.split("\n")
        if len(converted) != len(lines):
            raise RuntimeError("OPENCC_LINE_COUNT_MISMATCH")
        return converted

    raise RuntimeError("OPENCC_UNAVAILABLE")


def _srt_timestamp(seconds_val: float) -> str:
    ms = int(round(seconds_val * 1000))
    total_sec, rem_ms = divmod(ms, 1000)
    hours, rem_sec = divmod(total_sec, 3600)
    minutes, secs = divmod(rem_sec, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{rem_ms:03d}"


def format_for_claude(out_dir: Path, ep: int, segs: list[dict], meta: dict) -> dict[str, Path]:
    """Generate Claude-facing draft TXT, JSON, and SRT with Firstory pre-roll trim and hallucination guard."""
    claude_dir = out_dir / "for-claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    cleaned = [dict(s) for s in segs]
    intro = next((i for i, s in enumerate(cleaned) if s["start"] < 180 and "歡迎收聽" in s["text"]), None)
    ad_trimmed = cleaned[intro]["start"] if intro else 0.0
    if intro:
        cleaned = cleaned[intro:]
    for seg in cleaned:
        if "\ufffd" in seg["text"] or re.search(r"((\S) ){10,}", seg["text"]):
            seg["text"] = "〔此處辨識不清〕"

    head = [
        f"# EP{ep} 逐字稿（ASR 草稿）",
        f"來源：Firstory 正式上架音檔，非錄音母帶。音檔 SHA256 {meta['audio_sha256']}",
        f"音檔網址：{meta['audio_url']}",
        f"引擎：{meta['engine']}／{meta['model']}，OpenCC s2twp；未經人工校對",
        f"已切除片頭 Firstory 廣告 {ad_trimmed:.0f} 秒（時間軸仍對應原音檔）" if ad_trimmed else "片頭無廣告",
        "",
    ]
    txt_lines = head + [f"[{int(s['start'] // 60):02d}:{int(s['start'] % 60):02d}] {s['text']}" for s in cleaned]
    txt_path = claude_dir / f"EP{ep}-逐字稿-ASR草稿.txt"
    seg_path = claude_dir / f"EP{ep}-逐字稿-ASR草稿.segments.json"
    srt_path = claude_dir / f"ep{ep}.srt"

    txt_path.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")
    seg_path.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
    srt_blocks = [
        f"{idx}\n{_srt_timestamp(s['start'])} --> {_srt_timestamp(max(s['end'], s['start'] + 0.01))}\n{s['text']}\n"
        for idx, s in enumerate(cleaned, 1)
    ]
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
    return {"txt": txt_path, "segments": seg_path, "srt": srt_path}


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def process_episode(
    ep: int,
    item: dict,
    *,
    out_dir: Path,
    audio_dir: Path,
    podcast_dir: Path,
    drive_folder_id: str,
    whisper_python: str,
    node_bin: str,
    opencc_bin: str | None,
    asr_model: str = DEFAULT_ASR_MODEL,
    asr_command: list[str] | None = None,
    credentials_path: str | None = None,
    drive_api_base: str | None = None,
    allow_loopback_http: bool = False,
    skip_opencc: bool = False,
) -> dict:
    """Download, transcribe, build runtime podcast artifacts, and upload to Drive for one episode."""
    tag = f"ep{ep:02d}"
    ep_code = f"ep{ep}"
    ep_upper = f"EP{ep}"
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    audio_path = audio_dir / f"{ep_code}.mp3"
    if audio_path.exists() and audio_path.stat().st_size > 0:
        audio_bytes = audio_path.read_bytes()
    else:
        audio_bytes = _fetch_bytes(item["url"], timeout=300, allow_loopback_http=allow_loopback_http)
        _atomic_write_bytes(audio_path, audio_bytes)
    audio_sha = hashlib.sha256(audio_bytes).hexdigest()

    meta_path = out_dir / f"{tag}.meta.json"
    seg_out_path = out_dir / f"{tag}.segments.json"
    txt_out_path = out_dir / f"{tag}.txt"

    if meta_path.exists() and seg_out_path.exists() and txt_out_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        segs = json.loads(seg_out_path.read_text(encoding="utf-8"))
    else:
        raw_asr_path = out_dir / f"{tag}.asr-raw.json"
        t0 = time.monotonic()
        if asr_command is not None:
            cmd = [*asr_command, str(audio_path), str(raw_asr_path)]
        else:
            if not whisper_python or not Path(whisper_python).exists():
                raise RuntimeError("WHISPER_PYTHON_MISSING")
            worker_script = Path(__file__).resolve().with_name("asr_worker.py")
            cmd = [
                whisper_python,
                "-B",
                str(worker_script),
                str(audio_path),
                str(raw_asr_path),
                "--model",
                asr_model,
                "--device",
                "cpu",
                "--compute-type",
                "int8",
                "--cpu-threads",
                os.environ.get("JCV_ASR_CPU_THREADS", "4"),
                "--language",
                "zh",
                "--initial-prompt",
                DEFAULT_PROMPT,
            ]
        asr_env = {
            **os.environ,
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", "4"),
            "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS", "4"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        subprocess.run(cmd, env=asr_env, check=True, timeout=7200)
        took = round(time.monotonic() - t0, 1)
        raw_payload = json.loads(raw_asr_path.read_text(encoding="utf-8"))
        segs = [
            {"start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2), "text": str(s["text"]).strip()}
            for s in raw_payload["segments"]
        ]
        if not skip_opencc:
            converted = convert_s2twp([s["text"] for s in segs], opencc_bin, whisper_python=whisper_python)
            for seg, tw_text in zip(segs, converted):
                seg["text"] = tw_text

        _atomic_write_bytes(txt_out_path, ("\n".join(s["text"] for s in segs) + "\n").encode("utf-8"))
        _atomic_write_bytes(seg_out_path, json.dumps(segs, ensure_ascii=False, indent=1).encode("utf-8"))
        meta = {
            "episode": ep,
            "title": item["title"],
            "pubDate": item["pubDate"],
            "audio_url": item["url"],
            "audio_sha256": audio_sha,
            "audio_seconds": raw_payload.get("audio_seconds", 0.0),
            "engine": raw_payload.get("engine", "faster-whisper (mac-mini)"),
            "model": raw_payload.get("model", asr_model),
            "initial_prompt": DEFAULT_PROMPT,
            "transcription_seconds": took,
            "segments": len(segs),
            "machine_transcript_unreviewed": True,
            "postprocess": "none" if skip_opencc else "OpenCC s2twp",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))

    claude_files = format_for_claude(out_dir, ep, segs, meta)

    ep_dir = podcast_dir / ep_code
    ep_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    transcript_md = ep_dir / f"{ep_code}-逐字稿.md"
    authority_file = ep_dir / "transcript-authority.json"
    required_files = ("published.mp3", "published-asr.srt", "published-audio-source.json")

    if authority_file.exists() and transcript_md.exists():
        pass
    elif any((ep_dir / name).exists() for name in (*required_files, transcript_md.name, "transcript-authority.json")):
        raise RuntimeError(f"PARTIAL_EPISODE_STATE:{ep_code}")
    else:
        srt_bytes = claude_files["srt"].read_bytes()
        if not srt_bytes:
            raise RuntimeError("EMPTY_SRT")
        source_doc = {
            "episode": ep_code,
            "kind": "official_published_audio_not_recording_master",
            "title": meta["title"],
            "enclosure_url": meta["audio_url"],
            "pubDate": meta["pubDate"],
            "path": f"{ep_code}/published.mp3",
            "bytes": len(audio_bytes),
            "sha256": audio_sha,
            "duration_seconds": meta["audio_seconds"],
            "transcript_policy": "Firstory 正式上架音檔，非錄音母帶；ASR 未聽校，只供回看脈絡。",
        }
        _atomic_write_bytes(ep_dir / "published.mp3", audio_bytes)
        _atomic_write_bytes(ep_dir / "published-asr.srt", srt_bytes)
        _atomic_write_bytes(
            ep_dir / "published-audio-source.json",
            (json.dumps(source_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        if not node_bin or not Path(node_bin).exists():
            raise RuntimeError("NODE_BINARY_MISSING")
        model_label = f"faster-whisper/{asr_model}"
        build_cmd = [
            node_bin,
            str(podcast_dir / "tools/build-transcript.mjs"),
            ep_code,
            "--srt",
            f"{ep_code}/published-asr.srt",
            "--audio",
            f"{ep_code}/published.mp3",
            "--model",
            model_label,
        ]
        subprocess.run([*build_cmd, "--check"], cwd=podcast_dir, check=True, timeout=180)
        subprocess.run(build_cmd, cwd=podcast_dir, check=True, timeout=180)
        md_sha = hashlib.sha256(transcript_md.read_bytes()).hexdigest()
        select_cmd = [
            node_bin,
            str(podcast_dir / "tools/select-prior-transcript.mjs"),
            ep_code,
            "--path",
            f"{ep_code}/{ep_code}-逐字稿.md",
            "--sha256",
            md_sha,
            "--reason",
            "同集 Firstory 上架音檔 ASR 初稿，僅供前集回看",
            "--by",
            "auto-transcript (mac-mini)",
        ]
        subprocess.run(select_cmd, cwd=podcast_dir, check=True, timeout=180)

    upload_pairs: list[tuple[Path, str]] = [
        (claude_files["txt"], claude_files["txt"].name),
        (transcript_md, f"{ep_upper}-逐字稿-正式ASR初稿.md"),
        (authority_file, f"{ep_upper}-transcript-authority.json"),
    ]
    for selection_file in sorted(ep_dir.glob("transcript-selection*.json")):
        upload_pairs.append((selection_file, f"{ep_upper}-{selection_file.name}"))

    upload_summary = upload_files_ignore_existing(
        drive_folder_id,
        upload_pairs,
        credentials_path=credentials_path,
        api_base=drive_api_base,
    )
    return {
        "episode": ep,
        "audio_sha256": audio_sha,
        "segments": len(segs),
        "upload": upload_summary,
    }


def _send_throttled_error_alert(
    state_dir: Path,
    error_key: str,
    title: str,
    body: str,
    *,
    env: dict[str, str] | None = None,
    now_utc: datetime | None = None,
    cooldown: int = 21600,
) -> bool:
    now_ts = int((now_utc or datetime.now(timezone.utc)).timestamp())
    err_path = state_dir / "error-alert-state.json"
    err_state = load_json_or_default(err_path, {"last_error_key": "", "last_error_alerted_at": 0})
    if err_state.get("last_error_key") == error_key and now_ts - int(err_state.get("last_error_alerted_at", 0)) < cooldown:
        return False
    send_alert(state_dir, "auto-transcript", title, body, severity="error", env=env, now_utc=now_utc)
    atomic_write_json(err_path, {"last_error_key": error_key, "last_error_alerted_at": now_ts})
    return True


def _clear_error_alert_state(state_dir: Path) -> None:
    err_path = state_dir / "error-alert-state.json"
    if err_path.exists():
        err_state = load_json_or_default(err_path, {})
        if err_state.get("last_error_key"):
            atomic_write_json(err_path, {"last_error_key": "", "last_error_alerted_at": 0})


def run_once(
    *,
    feed_url: str,
    podcast_dir: Path,
    state_dir: Path,
    out_dir: Path,
    audio_dir: Path,
    drive_folder_id: str,
    whisper_python: str,
    node_bin: str,
    opencc_bin: str | None,
    asr_model: str = DEFAULT_ASR_MODEL,
    asr_command: list[str] | None = None,
    credentials_path: str | None = None,
    drive_api_base: str | None = None,
    ignore_recording_window: bool = False,
    now_utc: datetime | None = None,
    allow_loopback_http: bool = False,
    skip_opencc: bool = False,
    env: dict[str, str] | None = None,
) -> dict:
    """Poll RSS and process any episode newer than <state_dir>/state-last-ep."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_dir / "auto-transcript.lock"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("BUSY_AUTO_TRANSCRIPT_LOCK")
            return {"status": "BUSY"}

        if not ignore_recording_window and in_recording_window(now_utc):
            print("SKIP_RECORDING_WINDOW")
            return {"status": "SKIP_RECORDING_WINDOW"}

        state_ep_file = state_dir / "state-last-ep"
        if not state_ep_file.is_file():
            _send_throttled_error_alert(
                state_dir,
                "STATE_LAST_EP_MISSING",
                "缺少 state-last-ep 狀態檔",
                f"請先建立 {state_ep_file}（例如寫入已完成的最新集數 78），避免重跑全部歷史集數。",
                env=env,
                now_utc=now_utc,
            )
            raise RuntimeError("STATE_LAST_EP_MISSING")
        last_text = state_ep_file.read_text(encoding="utf-8").strip()
        if not last_text.isdigit():
            raise RuntimeError("STATE_LAST_EP_INVALID")
        last_ep = int(last_text)

        rss_bytes = _fetch_bytes(feed_url, timeout=60, allow_loopback_http=allow_loopback_http, max_bytes=16 * 1024 * 1024)
        items = parse_feed_items(rss_bytes)
        if not items:
            _clear_error_alert_state(state_dir)
            return {"status": "NO_ITEMS", "last_ep": last_ep}
        latest_ep = max(items)
        if latest_ep <= last_ep:
            _clear_error_alert_state(state_dir)
            return {"status": "UP_TO_DATE", "last_ep": last_ep, "latest_ep": latest_ep}

        processed = []
        for ep in range(last_ep + 1, latest_ep + 1):
            if ep not in items:
                raise RuntimeError(f"EPISODE_MISSING_IN_FEED:{ep}")
            print(f"=== auto-transcript processing ep{ep}")
            res = process_episode(
                ep,
                items[ep],
                out_dir=out_dir,
                audio_dir=audio_dir,
                podcast_dir=podcast_dir,
                drive_folder_id=drive_folder_id,
                whisper_python=whisper_python,
                node_bin=node_bin,
                opencc_bin=opencc_bin,
                asr_model=asr_model,
                asr_command=asr_command,
                credentials_path=credentials_path,
                drive_api_base=drive_api_base,
                allow_loopback_http=allow_loopback_http,
                skip_opencc=skip_opencc,
            )
            _atomic_write_bytes(state_ep_file, f"{ep}\n".encode("utf-8"))
            processed.append(res)
            print(f"=== auto-transcript completed ep{ep}")
        _clear_error_alert_state(state_dir)
        return {"status": "PROCESSED", "processed": processed, "last_ep": latest_ep}
    except Exception as exc:
        err_kind = exc.code if isinstance(exc, DriveStop) else type(exc).__name__
        detail = exc.detail if isinstance(exc, DriveStop) else str(exc)[:200]
        if str(exc) != "STATE_LAST_EP_MISSING":
            _send_throttled_error_alert(
                state_dir,
                f"{err_kind}:{detail}",
                "自動逐字稿執行失敗",
                f"錯誤：{err_kind} ({detail})",
                env=env,
                now_utc=now_utc,
            )
        raise
    finally:
        os.close(lock_fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mac-mini auto-transcript job.")
    parser.add_argument("--feed-url", default=os.environ.get("JCV_PODCAST_FEED_URL", DEFAULT_FEED_URL))
    parser.add_argument("--podcast-dir", default=os.environ.get("JCV_PODCAST_RUNTIME_DIR", DEFAULT_PODCAST_DIR))
    parser.add_argument("--state-dir", default=os.environ.get("JCV_OPS_STATE_DIR", DEFAULT_STATE_DIR))
    parser.add_argument("--out-dir", default=os.environ.get("JCV_TRANSCRIPT_OUT_DIR", ""))
    parser.add_argument("--audio-dir", default=os.environ.get("JCV_TRANSCRIPT_AUDIO_DIR", ""))
    parser.add_argument("--drive-folder-id", default=os.environ.get("JCV_DRIVE_INBOX_ID", ""))
    parser.add_argument("--whisper-python", default=os.environ.get("JCV_WHISPER_PYTHON", DEFAULT_WHISPER_PYTHON))
    parser.add_argument("--node-bin", default=os.environ.get("JCV_NODE_BIN", shutil.which("node") or ""))
    parser.add_argument(
        "--opencc-bin",
        default=os.environ.get("JCV_OPENCC_BIN", ""),
    )
    parser.add_argument("--asr-model", default=os.environ.get("JCV_ASR_MODEL", DEFAULT_ASR_MODEL))
    parser.add_argument("--asr-command", default="", help="Optional shell-split test ASR command override")
    parser.add_argument("--credentials", default=os.environ.get("JCV_DRIVE_CREDENTIALS", ""))
    parser.add_argument("--drive-api-base", default=os.environ.get("DRIVE_API_BASE", ""))
    parser.add_argument("--ignore-recording-window", action="store_true")
    parser.add_argument("--allow-loopback-http", action="store_true")
    parser.add_argument("--skip-opencc", action="store_true")
    parser.add_argument("--now-iso", default="", help="ISO-8601 timestamp override for tests")
    args = parser.parse_args(argv)
    if not args.drive_folder_id:
        parser.error("--drive-folder-id or JCV_DRIVE_INBOX_ID is required")

    state_dir = Path(args.state_dir)
    out_dir = Path(args.out_dir) if args.out_dir else (state_dir / "out")
    audio_dir = Path(args.audio_dir) if args.audio_dir else (state_dir / "published-audio")
    now_utc = datetime.fromisoformat(args.now_iso) if args.now_iso else None
    asr_cmd = shlex.split(args.asr_command) if args.asr_command else None

    try:
        run_once(
            feed_url=args.feed_url,
            podcast_dir=Path(args.podcast_dir),
            state_dir=state_dir,
            out_dir=out_dir,
            audio_dir=audio_dir,
            drive_folder_id=args.drive_folder_id,
            whisper_python=args.whisper_python,
            node_bin=args.node_bin,
            opencc_bin=args.opencc_bin or None,
            asr_model=args.asr_model,
            asr_command=asr_cmd,
            credentials_path=args.credentials or None,
            drive_api_base=args.drive_api_base or None,
            ignore_recording_window=args.ignore_recording_window,
            now_utc=now_utc,
            allow_loopback_http=args.allow_loopback_http,
            skip_opencc=args.skip_opencc,
        )
        return 0
    except Exception as exc:
        print(f"AUTO_TRANSCRIPT_FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
