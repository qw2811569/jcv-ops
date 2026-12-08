#!/usr/bin/env python3
"""Minimal Google Drive v3 REST API uploader (--ignore-existing + SHA-256 readback).

Uses Python standard library only. Never prints, logs, or writes credential values.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

JOBS_ROOT = Path(__file__).resolve().parents[1]
if str(JOBS_ROOT) not in sys.path:
    sys.path.insert(0, str(JOBS_ROOT))

from common.alert import _NoRedirect, allowed_endpoint, redact_secrets


DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
GOOGLE_API_BASE = "https://www.googleapis.com"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"
DEFAULT_CREDENTIALS = "~/.config/jcv/podcast-drive/oauth.json"
CREDENTIAL_KEYS = ("client_id", "client_secret", "refresh_token", "token_uri", "scope")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
MAX_LIST_PAGES = 200
LIST_PAGE_SIZE = 1000
FILE_FIELDS = "id,name,mimeType,parents,size,trashed"

MIME_BY_SUFFIX = {
    ".json": "application/json",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".srt": "text/plain",
    ".pdf": "application/pdf",
}


class DriveStop(RuntimeError):
    """Fail-closed Drive error with a machine-readable code and redacted detail."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def mime_for_name(name: str) -> str:
    return MIME_BY_SUFFIX.get(PurePosixPath(name).suffix.lower(), "application/octet-stream")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme, parsed.hostname, parsed.port)


def _google_reason(raw: bytes) -> str:
    try:
        value = json.loads(raw)
    except ValueError:
        return ""
    error = value.get("error") if isinstance(value, dict) else None
    if isinstance(error, str):
        return error[:80]
    if isinstance(error, dict):
        return str(error.get("status") or error.get("message") or "")[:160]
    return ""


class _Http:
    def __init__(self, timeout: int = 60) -> None:
        self.timeout = timeout
        self.opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None):
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read()
            except (OSError, http.client.HTTPException):
                data = b""
            finally:
                exc.close()
            return exc.code, dict(exc.headers or {}), data
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise DriveStop("TRANSPORT_ERROR", type(exc).__name__) from None


def load_oauth_credentials(path: str | Path | None = None) -> dict[str, str]:
    """Load OAuth installed-app refresh credentials from a 0600 file in a 0700 folder."""
    resolved = Path(os.path.expanduser(str(path or os.environ.get("JCV_DRIVE_CREDENTIALS") or DEFAULT_CREDENTIALS)))
    if not resolved.is_absolute():
        raise DriveStop("CREDENTIALS_PATH_NOT_ABSOLUTE")
    try:
        parent_stat = os.lstat(resolved.parent)
    except OSError as exc:
        raise DriveStop("CREDENTIALS_UNREADABLE", type(exc).__name__) from None
    if stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        raise DriveStop("CREDENTIALS_PARENT_UNSAFE")
    if stat.S_IMODE(parent_stat.st_mode) != 0o700 or parent_stat.st_uid != os.geteuid():
        raise DriveStop("CREDENTIALS_FOLDER_NOT_0700")
    try:
        info = os.lstat(resolved)
    except OSError as exc:
        raise DriveStop("CREDENTIALS_UNREADABLE", type(exc).__name__) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise DriveStop("CREDENTIALS_NOT_REGULAR_FILE")
    if info.st_uid != os.geteuid():
        raise DriveStop("CREDENTIALS_OWNER_MISMATCH")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise DriveStop("CREDENTIALS_MODE_NOT_0600")

    fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        again = os.fstat(handle.fileno())
        if (again.st_ino, again.st_dev) != (info.st_ino, info.st_dev) or stat.S_IMODE(again.st_mode) != 0o600:
            raise DriveStop("CREDENTIALS_CHANGED_WHILE_OPENING")
        raw = handle.read(65536)

    try:
        value = json.loads(raw)
    except ValueError:
        raise DriveStop("CREDENTIALS_INVALID", "not JSON") from None
    if not isinstance(value, dict):
        raise DriveStop("CREDENTIALS_INVALID", "not an object")
    for key in CREDENTIAL_KEYS:
        if not isinstance(value.get(key), str) or not value[key]:
            raise DriveStop("CREDENTIALS_INVALID", f"missing {key}")
    if DRIVE_SCOPE not in value["scope"].split():
        raise DriveStop("CREDENTIALS_SCOPE_NOT_DRIVE")
    try:
        allowed_endpoint(value["token_uri"], GOOGLE_TOKEN_URI)
    except ValueError as exc:
        raise DriveStop("ENDPOINT_NOT_ALLOWED", str(exc)) from None
    return {key: value[key] for key in CREDENTIAL_KEYS}


class _OAuthSession:
    def __init__(self, credentials: dict[str, str], http: _Http) -> None:
        self.credentials = credentials
        self.http = http
        self.token_uri = allowed_endpoint(credentials["token_uri"], GOOGLE_TOKEN_URI)
        self.secrets = [credentials["client_secret"], credentials["refresh_token"]]
        self.access_token: str | None = None
        self.expires_at = 0.0

    def redact(self, text: str) -> str:
        return redact_secrets(text, self.secrets)

    def refresh(self) -> None:
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "client_id": self.credentials["client_id"],
            "client_secret": self.credentials["client_secret"],
            "refresh_token": self.credentials["refresh_token"],
        }).encode("utf-8")
        status, _, raw = self.http.request(
            "POST",
            self.token_uri,
            {"Content-Type": "application/x-www-form-urlencoded"},
            body,
        )
        if status != 200:
            raise DriveStop("TOKEN_REFRESH_REJECTED", f"HTTP {status} {_google_reason(raw)}")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise DriveStop("TOKEN_REFRESH_INVALID", "not JSON") from None
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise DriveStop("TOKEN_REFRESH_INVALID", "missing access_token")
        scopes = str(payload.get("scope", "")).split()
        if DRIVE_SCOPE not in scopes:
            raise DriveStop("TOKEN_SCOPE_MISSING")
        self.access_token = token
        self.secrets.append(token)
        expires = payload.get("expires_in")
        self.expires_at = time.monotonic() + (float(expires) if isinstance(expires, (int, float)) else 3000.0) - 120.0

    def auth_headers(self) -> dict[str, str]:
        if not self.access_token or time.monotonic() >= self.expires_at:
            self.refresh()
        return {"Authorization": f"Bearer {self.access_token}"}


class DriveClient:
    """Minimal Drive v3 client supporting folder listing, download, and resumable upload."""

    def __init__(self, auth: _OAuthSession, http: _Http, api_base: str) -> None:
        self.auth = auth
        self.http = http
        try:
            self.base = allowed_endpoint(api_base, GOOGLE_API_BASE)
        except ValueError as exc:
            raise DriveStop("ENDPOINT_NOT_ALLOWED", str(exc)) from None

    def _url(self, rel_path: str, params: dict[str, str] | None = None) -> str:
        return self.base + rel_path + ("?" + urllib.parse.urlencode(params) if params else "")

    def _get(self, url: str) -> bytes:
        refreshed = False
        last = ""
        for attempt in range(4):
            if attempt:
                time.sleep(0.5 * attempt)
            try:
                status, _, raw = self.http.request("GET", url, self.auth.auth_headers())
            except DriveStop as exc:
                if exc.code != "TRANSPORT_ERROR":
                    raise
                last = exc.detail or exc.code
                continue
            if status == 200:
                return raw
            if status == 401 and not refreshed:
                refreshed = True
                self.auth.access_token = None
                continue
            if status == 429 or status >= 500:
                last = f"HTTP {status}"
                continue
            raise DriveStop("DRIVE_READ_REJECTED", f"HTTP {status} {_google_reason(raw)}")
        raise DriveStop("DRIVE_READ_FAILED", self.auth.redact(last))

    def metadata(self, file_id: str) -> dict:
        raw = self._get(self._url(f"/drive/v3/files/{file_id}", {"fields": FILE_FIELDS, "supportsAllDrives": "true"}))
        try:
            value = json.loads(raw)
        except ValueError:
            raise DriveStop("METADATA_INVALID") from None
        if not isinstance(value, dict) or value.get("id") != file_id:
            raise DriveStop("METADATA_ID_MISMATCH")
        return value

    def download(self, file_id: str) -> bytes:
        return self._get(self._url(f"/drive/v3/files/{file_id}", {"alt": "media", "supportsAllDrives": "true"}))

    def list_children(self, parent_id: str) -> list[dict]:
        rows: list[dict] = []
        seen_ids: set[str] = set()
        seen_tokens: set[str] = set()
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            params = {
                "q": f"'{parent_id}' in parents and trashed = false",
                "pageSize": str(LIST_PAGE_SIZE),
                "fields": f"nextPageToken,incompleteSearch,files({FILE_FIELDS})",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "spaces": "drive",
            }
            if token:
                params["pageToken"] = token
            raw = self._get(self._url("/drive/v3/files", params))
            try:
                value = json.loads(raw)
            except ValueError:
                raise DriveStop("LIST_INVALID") from None
            if not isinstance(value, dict) or value.get("incompleteSearch"):
                raise DriveStop("LIST_INCOMPLETE")
            files = value.get("files")
            if not isinstance(files, list):
                raise DriveStop("LIST_INVALID")
            for row in files:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("name"), str):
                    raise DriveStop("LIST_INVALID_ROW")
                if row["id"] in seen_ids:
                    raise DriveStop("LIST_DUPLICATE_ID")
                if parent_id not in (row.get("parents") or []):
                    raise DriveStop("LIST_ROW_OUTSIDE_PARENT")
                seen_ids.add(row["id"])
                if not row.get("trashed"):
                    rows.append(row)
            token = value.get("nextPageToken")
            if not token:
                return rows
            if token in seen_tokens:
                raise DriveStop("LIST_PAGE_TOKEN_REPEATED")
            seen_tokens.add(token)
        raise DriveStop("LIST_TOO_MANY_PAGES")

    def upload_resumable(self, name: str, parent_id: str, mime: str, data: bytes) -> dict:
        metadata = json.dumps({"name": name, "parents": [parent_id], "mimeType": mime}).encode("utf-8")
        start_url = self._url("/upload/drive/v3/files", {
            "uploadType": "resumable",
            "fields": FILE_FIELDS,
            "supportsAllDrives": "true",
        })
        if _origin(start_url) != _origin(self.base):
            raise DriveStop("WRITE_URL_OUTSIDE_API")
        status, headers, raw = self.http.request(
            "POST",
            start_url,
            {
                **self.auth.auth_headers(),
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": mime,
                "X-Upload-Content-Length": str(len(data)),
            },
            metadata,
        )
        if not (200 <= status < 300):
            raise DriveStop("UPLOAD_SESSION_REJECTED", f"HTTP {status} {_google_reason(raw)}")
        location = {k.lower(): v for k, v in headers.items()}.get("location")
        if not location or _origin(location) != _origin(self.base):
            raise DriveStop("UPLOAD_LOCATION_INVALID")
        put_status, _, put_raw = self.http.request(
            "PUT",
            location,
            {
                **self.auth.auth_headers(),
                "Content-Type": mime,
                "Content-Length": str(len(data)),
            },
            data,
        )
        if not (200 <= put_status < 300):
            raise DriveStop("UPLOAD_PUT_FAILED", f"HTTP {put_status} {_google_reason(put_raw)}")
        try:
            created = json.loads(put_raw)
        except ValueError:
            raise DriveStop("UPLOAD_RESPONSE_INVALID") from None
        if not isinstance(created, dict) or not ID_RE.match(str(created.get("id") or "")):
            raise DriveStop("UPLOAD_RESPONSE_NO_ID")
        return created


def upload_files_ignore_existing(
    folder_id: str,
    file_pairs: list[tuple[Path, str]],
    *,
    credentials_path: str | Path | None = None,
    api_base: str | None = None,
    timeout: int = 60,
) -> dict:
    """Upload files to a Drive folder, skipping names that already exist cleanly."""
    if not ID_RE.match(folder_id):
        raise DriveStop("INVALID_FOLDER_ID")
    creds = load_oauth_credentials(credentials_path)
    http = _Http(timeout=timeout)
    auth = _OAuthSession(creds, http)
    try:
        base = api_base if api_base is not None else os.environ.get("DRIVE_API_BASE", GOOGLE_API_BASE)
        drive = DriveClient(auth, http, base)
        root_meta = drive.metadata(folder_id)
        if root_meta.get("mimeType") != FOLDER_MIME or root_meta.get("trashed"):
            raise DriveStop("TARGET_NOT_FOLDER")
        existing = drive.list_children(folder_id)
        by_name: dict[str, list[dict]] = {}
        for row in existing:
            by_name.setdefault(row["name"], []).append(row)

        results = []
        for local_path, remote_name in file_pairs:
            matches = by_name.get(remote_name, [])
            if len(matches) > 1:
                raise DriveStop("FILE_NAME_AMBIGUOUS", remote_name)
            if len(matches) == 1:
                results.append({
                    "name": remote_name,
                    "action": "SKIPPED_EXISTING",
                    "file_id": matches[0]["id"],
                })
                continue
            if local_path.is_symlink() or not local_path.is_file():
                raise DriveStop("LOCAL_FILE_MISSING_OR_SYMLINK", str(local_path))
            data = local_path.read_bytes()
            expected_sha = sha256_bytes(data)
            mime = mime_for_name(remote_name)
            created = drive.upload_resumable(remote_name, folder_id, mime, data)
            file_id = created["id"]

            meta = drive.metadata(file_id)
            if meta.get("name") != remote_name or meta.get("parents") != [folder_id] or meta.get("trashed"):
                raise DriveStop("READBACK_SCOPE_MISMATCH", remote_name)
            if str(meta.get("size")) != str(len(data)):
                raise DriveStop("READBACK_BYTES_MISMATCH", remote_name)
            downloaded = drive.download(file_id)
            if len(downloaded) != len(data) or sha256_bytes(downloaded) != expected_sha:
                raise DriveStop("READBACK_SHA_MISMATCH", remote_name)

            by_name.setdefault(remote_name, []).append(meta)
            results.append({
                "name": remote_name,
                "action": "UPLOADED",
                "file_id": file_id,
                "bytes": len(data),
                "sha256": expected_sha,
            })
        return {"status": "DONE", "folder_id": folder_id, "files": results}
    except DriveStop as exc:
        raise DriveStop(exc.code, auth.redact(exc.detail)) from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload files to Google Drive folder (--ignore-existing).")
    parser.add_argument("--folder-id", required=True)
    parser.add_argument("--credentials", default=None)
    parser.add_argument("--api-base", default=None)
    parser.add_argument("files", nargs="+", help="local_path[:remote_name]")
    args = parser.parse_args(argv)

    pairs: list[tuple[Path, str]] = []
    for item in args.files:
        if ":" in item:
            local_s, remote_name = item.rsplit(":", 1)
        else:
            local_s, remote_name = item, Path(item).name
        pairs.append((Path(local_s), remote_name))

    try:
        summary = upload_files_ignore_existing(
            args.folder_id,
            pairs,
            credentials_path=args.credentials,
            api_base=args.api_base,
        )
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except DriveStop as exc:
        print(json.dumps({"status": "STOPPED", "error": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
