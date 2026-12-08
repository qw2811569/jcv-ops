#!/usr/bin/env python3
"""Standalone faster-whisper worker executed inside mac-mini's ASR venv.

Keeps faster_whisper / ctranslate2 imports isolated from standard-library scripts
so offline unit tests and control logic run without ASR packages installed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


DEFAULT_PROMPT = (
    "以下是繁體中文的台灣財經節目《韭菜之聲》，主持人奎叔，內容談台股、外資、投信、"
    "八大官股、法人買賣超、族群輪動、誰先表態、選股名單、台積電、輝達、台達電、鴻海、"
    "緯創、技嘉、廣達、日月光、聯發科、加權指數、櫃買、期貨空單。"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transcribe an audio file using faster-whisper.")
    parser.add_argument("audio_path")
    parser.add_argument("output_json")
    parser.add_argument("--model", default="large-v3")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--cpu-threads", type=int, default=4)
    parser.add_argument("--language", default="zh")
    parser.add_argument("--initial-prompt", default=DEFAULT_PROMPT)
    args = parser.parse_args(argv)

    from faster_whisper import WhisperModel  # type: ignore

    model = WhisperModel(
        args.model,
        device=args.device,
        compute_type=args.compute_type,
        cpu_threads=args.cpu_threads,
        local_files_only=True,
    )
    segments_iter, info = model.transcribe(
        args.audio_path,
        language=args.language,
        initial_prompt=args.initial_prompt,
        condition_on_previous_text=False,
        vad_filter=True,
    )
    segments = [
        {
            "start": round(float(seg.start), 2),
            "end": round(float(seg.end), 2),
            "text": seg.text.strip(),
        }
        for seg in segments_iter
    ]
    payload = {
        "engine": f"faster-whisper ({args.compute_type}, cpu_threads={args.cpu_threads}, local_files_only)",
        "model": args.model,
        "audio_seconds": round(float(getattr(info, "duration", 0.0) or 0.0), 1),
        "segments": segments,
    }
    out = Path(args.output_json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
