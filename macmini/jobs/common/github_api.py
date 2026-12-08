#!/usr/bin/env python3
"""Read-only GitHub REST API client (urllib + gh CLI fallback) for mac-mini ops monitors.

Uses Python standard library only. Never prints or logs tokens.
"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import urllib.error
import urllib.request

from common.alert import allowed_endpoint, build_no_redirect_opener, redact_secrets, resolve_runtime_secrets


GITHUB_API_DEFAULT = "https://api.github.com"


class GitHubApiError(RuntimeError):
    """Raised when a GitHub API request fails or returns non-JSON."""


class GitHubClient:
    """Thin read-only GitHub API wrapper supporting token HTTP or `gh api` fallback."""

    def __init__(
        self,
        *,
        api_base: str | None = None,
        token: str | None = None,
        timeout: int = 20,
        gh_bin: str = "gh",
        env: dict[str, str] | None = None,
    ) -> None:
        base_env = dict(os.environ if env is None else env)
        raw_base = api_base if api_base is not None else base_env.get("GITHUB_API_BASE", GITHUB_API_DEFAULT)
        self.api_base = allowed_endpoint(raw_base, GITHUB_API_DEFAULT)
        resolved, _ = resolve_runtime_secrets(base_env)
        self.token = token if token is not None else (resolved.get("GITHUB_TOKEN") or resolved.get("GH_TOKEN") or "")
        self.timeout = timeout
        self.gh_bin = gh_bin
        self.opener = build_no_redirect_opener()
        self.env = base_env

    def get_json(self, endpoint: str):
        """Fetch JSON from a relative GitHub API endpoint like 'repos/owner/name/commits/main'."""
        rel = "/" + endpoint.lstrip("/")
        if self.token or self.api_base != GITHUB_API_DEFAULT:
            url = self.api_base + rel
            headers = {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "jcv-ops-macmini-monitor",
            }
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(url, method="GET", headers=headers)
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                    return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                exc.close()
                raise GitHubApiError(f"HTTP_{exc.code}") from None
            except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
                raise GitHubApiError(redact_secrets(type(exc).__name__, [self.token])) from None

        try:
            proc = subprocess.run(
                [self.gh_bin, "api", endpoint.lstrip("/")],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=self.env,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise GitHubApiError(f"gh_exec_{type(exc).__name__}") from None
        if proc.returncode != 0:
            raise GitHubApiError(f"gh_exit_{proc.returncode}")
        try:
            return json.loads(proc.stdout)
        except ValueError:
            raise GitHubApiError("gh_invalid_json") from None
