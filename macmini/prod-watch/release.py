#!/usr/bin/env python3
"""Immutable release manager for macmini/prod-watch (CD-1).

Production uses pinned Python 3.14 (`/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I -B`).
Standard library only, still compatible with Python 3.9.
Supports:
  - preflight: verify source tree and external runtime config.json (never reads .env secrets)
  - prepare:   atomically materialize an immutable release dir with SHA256SUMS
  - activate:  verify SHA256SUMS integrity and atomically switch `current` symlink
  - verify:    validate SHA256SUMS and reject symlinks, traversal, or unexpected files
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PROD_WATCH_CONFIG_SCHEMA = "jcv.prod-watch-config/v1"


class ReleaseError(RuntimeError):
    """Error raised during release preflight, prepare, activate, or verify."""


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_dir(dir_path: Path) -> None:
    try:
        fd = os.open(str(dir_path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _assert_regular_file(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ReleaseError(f"{label} must not be a symlink: {path}")
    if not path.is_file():
        raise ReleaseError(f"missing {label}: {path}")


def _assert_real_dir(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ReleaseError(f"{label} must not be a symlink: {path}")
    if not path.is_dir():
        raise ReleaseError(f"missing {label} directory: {path}")


def _validate_python_syntax(path: Path, label: str) -> None:
    try:
        src = path.read_text(encoding="utf-8")
        compile(src, str(path), "exec")
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        raise ReleaseError(f"{label} syntax/read check failed: {type(exc).__name__}: {exc}") from None


def _validate_prod_watch_config(path: Path, label: str) -> None:
    _assert_regular_file(path, label)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ReleaseError(f"{label} JSON parse failed: {type(exc).__name__}: {exc}") from None
    if not isinstance(doc, dict):
        raise ReleaseError(f"{label} root must be a JSON object")
    if doc.get("schema") != PROD_WATCH_CONFIG_SCHEMA:
        raise ReleaseError(
            f"{label} schema must be {PROD_WATCH_CONFIG_SCHEMA!r}, got {doc.get('schema')!r}"
        )


def _iter_release_files(release_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(str(release_dir), followlinks=False):
        if ".git" in dirs:
            raise ReleaseError(f".git directory forbidden inside release: {release_dir}")
        for dname in dirs:
            dpath = Path(root) / dname
            if dpath.is_symlink():
                raise ReleaseError(f"symlink directory forbidden inside release: {dpath}")
        for fname in filenames:
            if fname == ".git":
                raise ReleaseError(f".git file forbidden inside release: {release_dir}")
            fpath = Path(root) / fname
            if fpath.is_symlink():
                raise ReleaseError(f"symlink file forbidden inside release: {fpath}")
            files.append(fpath)
    files.sort()
    return files


def verify_release_dir(release_dir: Path) -> tuple[bool, str, list[str]]:
    """Verify SHA256SUMS and file inventory inside `release_dir`."""
    try:
        _assert_real_dir(release_dir, "release_dir")
    except ReleaseError as exc:
        return False, str(exc), []

    sums_path = release_dir / "SHA256SUMS"
    if sums_path.is_symlink() or not sums_path.is_file():
        return False, f"missing or invalid SHA256SUMS: {sums_path}", []

    try:
        lines = sums_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"unreadable SHA256SUMS: {type(exc).__name__}", []

    expected: dict[str, str] = {}
    for idx, line in enumerate(lines, 1):
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not SHA256_RE.fullmatch(parts[0]):
            return False, f"malformed SHA256SUMS line {idx}", []
        rel = parts[1]
        if rel in expected:
            return False, f"duplicate entry in SHA256SUMS: {rel}", []
        expected[rel] = parts[0]

    if not expected:
        return False, "SHA256SUMS has no entries", []

    release_real = release_dir.resolve()
    for rel, exp_hash in expected.items():
        if "\x00" in rel or "\\" in rel or ".." in Path(rel).parts or rel.startswith("/"):
            return False, f"unsafe path in SHA256SUMS: {rel}", []
        target = release_dir / rel
        if target.is_symlink() or not target.is_file():
            return False, f"missing release file: {rel}", []
        try:
            target_real = target.resolve()
            if not target_real.is_relative_to(release_real):
                return False, f"path escapes release_dir: {rel}", []
        except OSError as exc:
            return False, f"unresolvable path ({type(exc).__name__}): {rel}", []
        actual = _file_sha256(target)
        if actual != exp_hash:
            return False, f"checksum mismatch: {rel}", []

    try:
        actual_rels = {
            fpath.relative_to(release_dir).as_posix()
            for fpath in _iter_release_files(release_dir)
            if fpath.relative_to(release_dir).as_posix() != "SHA256SUMS"
        }
    except ReleaseError as exc:
        return False, str(exc), []

    unexpected = sorted(actual_rels - set(expected.keys()))
    if unexpected:
        return False, f"unexpected release file(s): {', '.join(unexpected[:5])}", []

    return True, "ok", sorted(expected.keys())


def cmd_preflight(source_dir: Path, runtime_root: Path) -> dict:
    if sys.version_info < (3, 9):
        raise ReleaseError(f"Python 3.9+ required, got {sys.version.split()[0]}")

    _assert_real_dir(source_dir, "source_dir")
    src_pw_dir = source_dir / "macmini" / "prod-watch"
    _assert_real_dir(src_pw_dir, "source macmini/prod-watch")

    src_script = src_pw_dir / "prod_watch.py"
    src_produce = src_pw_dir / "produce_check.py"
    src_band = src_pw_dir / "band_check.py"
    src_feed = src_pw_dir / "feed_offload.py"
    src_release = src_pw_dir / "release.py"
    src_config = src_pw_dir / "config.json"

    _assert_regular_file(src_script, "source prod_watch.py")
    _assert_regular_file(src_produce, "source produce_check.py")
    _validate_python_syntax(src_produce, "source produce_check.py")
    _assert_regular_file(src_band, "source band_check.py")
    _validate_python_syntax(src_band, "source band_check.py")
    _assert_regular_file(src_feed, "source feed_offload.py")
    _validate_python_syntax(src_feed, "source feed_offload.py")
    _assert_regular_file(src_release, "source release.py")
    _validate_python_syntax(src_script, "source prod_watch.py")
    _validate_python_syntax(src_release, "source release.py")
    _validate_prod_watch_config(src_config, "source config.json")

    _assert_real_dir(runtime_root, "runtime_root")
    ext_config = runtime_root / "config.json"
    _validate_prod_watch_config(ext_config, "external runtime config.json")

    return {
        "ok": True,
        "phase": "preflight",
        "python": sys.version.split()[0],
        "source_dir": str(source_dir),
        "runtime_root": str(runtime_root),
        "external_config": str(ext_config),
    }


def cmd_prepare(source_dir: Path, release_dir: Path, sha: str) -> dict:
    if not SHA40_RE.fullmatch(sha):
        raise ReleaseError(f"sha must be 40-char lowercase hex, got {sha!r}")

    _assert_real_dir(source_dir, "source_dir")
    src_pw_dir = source_dir / "macmini" / "prod-watch"
    src_script = src_pw_dir / "prod_watch.py"
    src_produce = src_pw_dir / "produce_check.py"
    src_band = src_pw_dir / "band_check.py"
    src_feed = src_pw_dir / "feed_offload.py"
    src_release = src_pw_dir / "release.py"
    src_config = src_pw_dir / "config.json"

    _assert_regular_file(src_script, "source prod_watch.py")
    _assert_regular_file(src_produce, "source produce_check.py")
    _validate_python_syntax(src_produce, "source produce_check.py")
    _assert_regular_file(src_band, "source band_check.py")
    _validate_python_syntax(src_band, "source band_check.py")
    _assert_regular_file(src_feed, "source feed_offload.py")
    _validate_python_syntax(src_feed, "source feed_offload.py")
    _assert_regular_file(src_release, "source release.py")
    _validate_python_syntax(src_script, "source prod_watch.py")
    _validate_python_syntax(src_release, "source release.py")
    _validate_prod_watch_config(src_config, "source config.json")

    if release_dir.is_symlink() or release_dir.exists():
        raise ReleaseError(f"immutable release_dir already exists: {release_dir}")

    releases_parent = release_dir.parent
    if releases_parent.is_symlink():
        raise ReleaseError(f"releases parent directory must not be a symlink: {releases_parent}")
    releases_parent.mkdir(parents=True, exist_ok=True, mode=0o755)

    staging_dir = releases_parent / f".staging-{sha[:12]}-{os.getpid()}-{secrets.token_hex(4)}"
    staging_dir.mkdir(parents=False, exist_ok=False, mode=0o755)
    try:
        files_spec = (
            (src_script, "prod_watch.py", 0o755),
            (src_produce, "produce_check.py", 0o644),
            (src_band, "band_check.py", 0o644),
            (src_feed, "feed_offload.py", 0o644),
            (src_release, "release.py", 0o755),
            (src_config, "config.default.json", 0o644),
        )
        for src_path, dest_name, mode in files_spec:
            dst_path = staging_dir / dest_name
            shutil.copyfile(str(src_path), str(dst_path))
            os.chmod(str(dst_path), mode)

        sum_lines: list[str] = []
        file_names: list[str] = []
        for fpath in _iter_release_files(staging_dir):
            rel = fpath.relative_to(staging_dir).as_posix()
            if rel == "SHA256SUMS":
                continue
            sum_lines.append(f"{_file_sha256(fpath)}  {rel}")
            file_names.append(rel)

        sums_path = staging_dir / "SHA256SUMS"
        sums_path.write_text("\n".join(sum_lines) + "\n", encoding="utf-8")
        os.chmod(str(sums_path), 0o644)

        ok, err, _ = verify_release_dir(staging_dir)
        if not ok:
            raise ReleaseError(f"staging verification failed: {err}")

        os.chmod(str(staging_dir), 0o755)
        os.rename(str(staging_dir), str(release_dir))
        _fsync_dir(releases_parent)
    except BaseException:
        if staging_dir.exists():
            shutil.rmtree(str(staging_dir), ignore_errors=True)
        raise

    return {
        "ok": True,
        "phase": "prepare",
        "sha": sha,
        "release_dir": str(release_dir),
        "files": file_names,
    }


def cmd_activate(target_dir: Path, link_path: Path) -> dict:
    _assert_real_dir(target_dir, "target release_dir")
    _assert_regular_file(target_dir / "prod_watch.py", "target prod_watch.py")
    _assert_regular_file(target_dir / "band_check.py", "target band_check.py")
    _assert_regular_file(target_dir / "feed_offload.py", "target feed_offload.py")
    _assert_regular_file(target_dir / "SHA256SUMS", "target SHA256SUMS")

    ok, err, verified_files = verify_release_dir(target_dir)
    if not ok:
        raise ReleaseError(f"cannot activate unverified release {target_dir}: {err}")

    if link_path.exists() and not link_path.is_symlink():
        raise ReleaseError(f"refusing to overwrite non-symlink path at {link_path}")

    link_parent = link_path.parent
    if link_parent.is_symlink():
        raise ReleaseError(f"link parent must not be a symlink: {link_parent}")
    link_parent.mkdir(parents=True, exist_ok=True, mode=0o755)

    tmp_link = link_parent / f".{link_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()

    os.symlink(str(target_dir), str(tmp_link))
    try:
        os.replace(str(tmp_link), str(link_path))
        _fsync_dir(link_parent)
    except BaseException:
        if tmp_link.is_symlink() or tmp_link.exists():
            tmp_link.unlink()
        raise

    return {
        "ok": True,
        "phase": "activate",
        "link": str(link_path),
        "target": str(target_dir),
        "verified_files": len(verified_files),
    }


def cmd_verify(release_dir: Path) -> dict:
    ok, err, verified_files = verify_release_dir(release_dir)
    if not ok:
        raise ReleaseError(err)
    return {
        "ok": True,
        "phase": "verify",
        "release_dir": str(release_dir),
        "verified_files": verified_files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Immutable release tool for macmini/prod-watch")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Validate source tree and external runtime config.json")
    p_pre.add_argument("--source-dir", required=True)
    p_pre.add_argument("--runtime-root", required=True)

    p_prep = sub.add_parser("prepare", help="Create immutable release directory with SHA256SUMS")
    p_prep.add_argument("--source-dir", required=True)
    p_prep.add_argument("--release-dir", required=True)
    p_prep.add_argument("--sha", required=True)

    p_act = sub.add_parser("activate", help="Verify release and atomically switch current symlink")
    p_act.add_argument("--target", required=True)
    p_act.add_argument("--link", required=True)

    p_ver = sub.add_parser("verify", help="Verify SHA256SUMS in an existing release directory")
    p_ver.add_argument("--release-dir", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "preflight":
            out = cmd_preflight(Path(args.source_dir), Path(args.runtime_root))
        elif args.command == "prepare":
            out = cmd_prepare(Path(args.source_dir), Path(args.release_dir), args.sha)
        elif args.command == "activate":
            out = cmd_activate(Path(args.target), Path(args.link))
        else:
            out = cmd_verify(Path(args.release_dir))
    except ReleaseError as exc:
        print(json.dumps({"ok": False, "command": args.command, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
