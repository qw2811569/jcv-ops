#!/usr/bin/env python3
"""Validator and security checks for JCV mac-mini CD contracts (jcv.cd-contract/v1).

Production uses pinned Python 3.14 (`/Volumes/JCV-Projects/runtime/_toolchains/python-3.14.11/bin/python3.14 -I`).
Standard library only, still compatible with Python 3.9.
Can be used standalone in each repo's CI or imported by cd_puller.py.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys

CONTRACT_SCHEMA = "jcv.cd-contract/v1"
REGISTRY_SCHEMA = "jcv.cd-registry/v1"

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REGISTRY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COMPONENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
HHMM_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def registry_entry_key(entry: dict) -> str:
    """Return the canonical registry key: explicit `id` when set, otherwise `repo`."""
    entry_id = entry.get("id")
    if isinstance(entry_id, str) and entry_id:
        return entry_id
    return str(entry["repo"])

WEEKDAY_NAMES = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}

ALLOWED_PLACEHOLDERS = frozenset({
    "sha",
    "prev_sha",
    "release_dir",
    "prev_release_dir",
    "runtime_root",
    "source_dir",
    "component_id",
    "current_link",
    "repo",
    "release_branch",
})

DISALLOWED_BINARIES = frozenset({"sudo", "su", "doas", "eval", "exec"})
SHELL_BINARIES = frozenset({"sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish"})
SHELL_INLINE_FLAGS = frozenset({"-c", "--command", "-s"})
FORBIDDEN_SHELL_TOKENS = ("&&", "||", ";", "|", "`", "$(", "${", ">", "<", "\n", "\r", "\x00")

CONTRACT_TOP_KEYS = frozenset({
    "schema",
    "repo",
    "release_branch",
    "required_checks",
    "blackout_windows",
    "manual_gate_paths",
    "components",
})

COMPONENT_KEYS = frozenset({
    "id",
    "runtime_root",
    "path_filters",
    "budget_sec",
    "requires_human",
    "blackout_windows",
    "preflight",
    "prepare_release",
    "activate",
    "healthcheck",
    "rollback",
    "natural_acceptance",
    "keep_releases",
    "lock_files",
    "maintenance_marker",
})


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_parent_traversal(text: str) -> bool:
    if "\x00" in text:
        return True
    normalized = text.replace("\\", "/")
    return any(part == ".." for part in normalized.split("/"))


def _validate_placeholders(arg: str, *, label: str) -> list[str]:
    errors: list[str] = []
    idx = 0
    n = len(arg)
    while idx < n:
        ch = arg[idx]
        if ch == "{":
            close = arg.find("}", idx + 1)
            if close == -1:
                errors.append(f"{label}: unmatched '{{' in argument {arg!r}")
                break
            name = arg[idx + 1 : close]
            if not name or "{" in name or name not in ALLOWED_PLACEHOLDERS:
                errors.append(f"{label}: unsupported placeholder '{{{name}}}' in argument {arg!r}")
            idx = close + 1
        elif ch == "}":
            errors.append(f"{label}: unmatched '}}' in argument {arg!r}")
            idx += 1
        else:
            idx += 1
    return errors


def _is_shell_inline_invocation(argv: list[str]) -> str | None:
    """Detect direct or `env`-wrapped (including nested `env`) shell `-c`/`-s` invocations."""
    idx = 0
    if not argv:
        return None
    while idx < len(argv) and os.path.basename(argv[idx]) == "env":
        idx += 1
        while idx < len(argv):
            token = argv[idx]
            if token in ("-S", "--split-string") or token.startswith("-S") or token.startswith("--split-string="):
                return "env -S shell splitting is forbidden"
            if token == "--":
                idx += 1
                break
            if token in ("-u", "--unset", "-P", "-C", "--chdir", "-a", "--argv0"):
                if idx + 1 >= len(argv):
                    return f"incomplete env flag '{token}'"
                idx += 2
                continue
            if token in ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug"):
                idx += 1
                continue
            if token.startswith(("-u", "-P", "-C", "-a")) and len(token) > 2:
                idx += 1
                continue
            if token.startswith(("--unset=", "--chdir=", "--argv0=")):
                idx += 1
                continue
            if token.startswith("-"):
                return f"unsupported env flag '{token}' is forbidden"
            if "=" in token and not token.startswith("/"):
                idx += 1
                continue
            break
    if idx >= len(argv):
        return None
    cmd = os.path.basename(argv[idx])
    if cmd in DISALLOWED_BINARIES:
        return f"command '{cmd}' is forbidden"
    if cmd in SHELL_BINARIES:
        for arg in argv[idx + 1 :]:
            if arg in SHELL_INLINE_FLAGS:
                return f"inline shell execution '{cmd} {arg}' is forbidden"
            if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
                flags = arg[1:]
                if "c" in flags or "s" in flags:
                    return f"inline shell execution '{cmd} {arg}' is forbidden"
    return None


def validate_argv_command(argv: object, *, label: str) -> list[str]:
    """Validate a single command as a fixed non-empty argv array without shell chaining."""
    errors: list[str] = []
    if not isinstance(argv, list) or not argv:
        return [f"{label}: command must be a non-empty argv array"]
    for i, item in enumerate(argv):
        if not isinstance(item, str) or not item:
            errors.append(f"{label}[{i}]: argument must be a non-empty string")
            continue
        if "\x00" in item:
            errors.append(f"{label}[{i}]: NUL byte is forbidden")
            continue
        if i == 0 and any(ws in item for ws in (" ", "\t", "\n", "\r")):
            errors.append(f"{label}[0]: executable must not contain whitespace: {item!r}")
        for tok in FORBIDDEN_SHELL_TOKENS:
            if tok in item:
                errors.append(f"{label}[{i}]: forbidden shell token {tok!r} in {item!r}")
        if _has_parent_traversal(item):
            errors.append(f"{label}[{i}]: path traversal '..' is forbidden in {item!r}")
        errors.extend(_validate_placeholders(item, label=f"{label}[{i}]"))

    if not errors:
        shell_err = _is_shell_inline_invocation(argv)
        if shell_err:
            errors.append(f"{label}: {shell_err}")
    return errors


def validate_relative_pattern(pattern: object, *, label: str) -> list[str]:
    if not isinstance(pattern, str) or not pattern:
        return [f"{label}: pattern must be a non-empty string"]
    if "\x00" in pattern or "\n" in pattern or "\r" in pattern:
        return [f"{label}: control characters are forbidden in pattern {pattern!r}"]
    if "\\" in pattern:
        return [f"{label}: backslash is forbidden in POSIX pattern {pattern!r}"]
    if pattern.startswith("/"):
        return [f"{label}: pattern must be relative (no leading '/'): {pattern!r}"]
    if _has_parent_traversal(pattern):
        return [f"{label}: path traversal '..' is forbidden in pattern {pattern!r}"]
    return []


def validate_blackout_window(win: object, *, label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(win, dict):
        return [f"{label}: blackout window must be an object"]
    kind = win.get("kind")
    if kind == "weekly":
        allowed = {"kind", "weekdays", "start", "end", "reason"}
        extra = set(win.keys()) - allowed
        if extra:
            errors.append(f"{label}: unknown weekly fields: {sorted(extra)}")
        weekdays = win.get("weekdays")
        if weekdays is not None:
            if not isinstance(weekdays, list) or not weekdays:
                errors.append(f"{label}.weekdays: must be a non-empty list")
            else:
                for idx, wd in enumerate(weekdays):
                    if isinstance(wd, str):
                        if wd.lower() not in WEEKDAY_NAMES:
                            errors.append(f"{label}.weekdays[{idx}]: invalid weekday {wd!r}")
                    elif _is_int(wd):
                        if not (0 <= wd <= 6):
                            errors.append(f"{label}.weekdays[{idx}]: weekday integer must be 0..6")
                    else:
                        errors.append(f"{label}.weekdays[{idx}]: invalid weekday type")
        for key in ("start", "end"):
            val = win.get(key)
            if not isinstance(val, str) or not HHMM_RE.fullmatch(val):
                errors.append(f"{label}.{key}: must match HH:MM (00:00..23:59)")
        if isinstance(win.get("start"), str) and isinstance(win.get("end"), str):
            if HHMM_RE.fullmatch(win["start"]) and HHMM_RE.fullmatch(win["end"]):
                if win["start"] == win["end"]:
                    errors.append(f"{label}: start and end must not be equal")
    elif kind == "hourly":
        allowed = {"kind", "start_minute", "end_minute", "reason"}
        extra = set(win.keys()) - allowed
        if extra:
            errors.append(f"{label}: unknown hourly fields: {sorted(extra)}")
        sm = win.get("start_minute")
        em = win.get("end_minute")
        if not _is_int(sm) or not (0 <= sm <= 59):
            errors.append(f"{label}.start_minute: must be integer 0..59")
        if not _is_int(em) or not (0 <= em <= 59):
            errors.append(f"{label}.end_minute: must be integer 0..59")
        if _is_int(sm) and _is_int(em) and sm >= em:
            errors.append(f"{label}: start_minute must be < end_minute")
    elif kind == "once":
        allowed = {"kind", "start_iso", "end_iso", "reason"}
        extra = set(win.keys()) - allowed
        if extra:
            errors.append(f"{label}: unknown once fields: {sorted(extra)}")
        parsed = {}
        for key in ("start_iso", "end_iso"):
            raw = win.get(key)
            if not isinstance(raw, str) or not raw:
                errors.append(f"{label}.{key}: must be a non-empty ISO timestamp")
                continue
            text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            try:
                dt = datetime.fromisoformat(text)
                if dt.tzinfo is None:
                    errors.append(f"{label}.{key}: must include timezone offset")
                else:
                    parsed[key] = dt
            except ValueError:
                errors.append(f"{label}.{key}: invalid ISO timestamp {raw!r}")
        if "start_iso" in parsed and "end_iso" in parsed:
            if parsed["start_iso"] >= parsed["end_iso"]:
                errors.append(f"{label}: start_iso must be earlier than end_iso")
    else:
        errors.append(f"{label}.kind: must be 'weekly', 'hourly', or 'once'")

    reason = win.get("reason")
    if reason is not None and not isinstance(reason, str):
        errors.append(f"{label}.reason: must be a string")
    return errors


def _lexical_posix_norm(path_str: str) -> PurePosixPath | None:
    if not isinstance(path_str, str) or not path_str.startswith("/"):
        return None
    if "\x00" in path_str or "\\" in path_str or _has_parent_traversal(path_str):
        return None
    parts = [p for p in path_str.split("/") if p and p != "."]
    return PurePosixPath("/" + "/".join(parts))


def _resolve_with_existing_ancestor(path_obj: Path) -> Path:
    """Resolve symlinks along existing ancestors even if the leaf does not exist yet."""
    suffix: list[str] = []
    cur = path_obj
    while True:
        try:
            if cur.exists() or cur.is_symlink():
                resolved_base = Path(os.path.realpath(cur))
                for part in reversed(suffix):
                    resolved_base = resolved_base / part
                return resolved_base
        except OSError:
            pass
        if cur == cur.parent:
            return Path(os.path.realpath(path_obj))
        suffix.append(cur.name)
        cur = cur.parent


def is_path_within_prefixes(
    path_str: str,
    allowed_prefixes: list[str],
    *,
    resolve_symlinks: bool = True,
) -> bool:
    """Return True iff path_str is lexically (and if checked on disk, physically) inside an allowed prefix."""
    norm_target = _lexical_posix_norm(path_str)
    if norm_target is None or not allowed_prefixes:
        return False

    lexical_match = False
    for raw_prefix in allowed_prefixes:
        norm_prefix = _lexical_posix_norm(raw_prefix)
        if norm_prefix is None:
            continue
        if norm_target == norm_prefix or norm_target.is_relative_to(norm_prefix):
            lexical_match = True
            break
    if not lexical_match:
        return False
    if not resolve_symlinks:
        return True

    real_target = _resolve_with_existing_ancestor(Path(str(norm_target)))
    for raw_prefix in allowed_prefixes:
        norm_prefix = _lexical_posix_norm(raw_prefix)
        if norm_prefix is None:
            continue
        real_prefix = _resolve_with_existing_ancestor(Path(str(norm_prefix)))
        if real_target == real_prefix or real_target.is_relative_to(real_prefix):
            return True
    return False


def validate_registry(registry: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(registry, dict):
        return ["registry root must be an object"]
    if registry.get("schema") != REGISTRY_SCHEMA:
        errors.append(f"registry.schema must be {REGISTRY_SCHEMA!r}")
    cd_root = registry.get("cd_root")
    if not isinstance(cd_root, str) or _lexical_posix_norm(cd_root) is None:
        errors.append("registry.cd_root must be a clean absolute path")
    gh_env_file = registry.get("github_env_file")
    if gh_env_file is not None and (not isinstance(gh_env_file, str) or not gh_env_file.strip() or "\x00" in gh_env_file):
        errors.append("registry.github_env_file must be a non-empty string")
    allow_local_raw = registry.get("allow_local_remotes", False)
    if not isinstance(allow_local_raw, bool):
        errors.append("registry.allow_local_remotes must be a boolean")
        allow_local = False
    else:
        allow_local = allow_local_raw
    if "require_ssd_mounted" in registry and not isinstance(registry["require_ssd_mounted"], bool):
        errors.append("registry.require_ssd_mounted must be a boolean")
    if "staging_root" in registry:
        errors.append("registry.staging_root is not allowed at top level; configure per repo in registry.repos[]")
    if "staging_min_free_gib" in registry:
        errors.append("registry.staging_min_free_gib is not allowed at top level; configure per repo in registry.repos[]")
    repos = registry.get("repos")
    if not isinstance(repos, list) or not repos:
        errors.append("registry.repos must be a non-empty list")
        return errors

    seen_keys: set[str] = set()
    seen_repo_branches: set[tuple[str, str]] = set()
    for idx, entry in enumerate(repos):
        prefix = f"registry.repos[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        has_id = "id" in entry
        entry_id = entry.get("id")
        id_valid = True
        if has_id:
            if not isinstance(entry_id, str) or not REGISTRY_ID_RE.fullmatch(entry_id):
                errors.append(f"{prefix}.id: must match {REGISTRY_ID_RE.pattern!r}")
                id_valid = False

        repo = entry.get("repo")
        repo_valid = isinstance(repo, str) and bool(REPO_RE.fullmatch(repo))
        if not repo_valid:
            errors.append(f"{prefix}.repo: must match 'owner/name'")

        branch = entry.get("release_branch")
        branch_valid = isinstance(branch, str) and bool(branch) and not branch.startswith("/") and not _has_parent_traversal(branch)
        if not branch_valid:
            errors.append(f"{prefix}.release_branch: must be a valid branch name")

        if id_valid and (has_id or repo_valid):
            key = registry_entry_key(entry)
            if key in seen_keys:
                if not has_id:
                    errors.append(f"{prefix}.id: multiple entries for repo {repo!r} omit id; duplicate key {key!r}")
                else:
                    errors.append(f"{prefix}.id: duplicate registry key {key!r}")
            else:
                seen_keys.add(key)

        if repo_valid and branch_valid:
            pair = (repo, branch)
            if pair in seen_repo_branches:
                errors.append(f"{prefix}: duplicate repo+release_branch {repo!r}@{branch!r}")
            else:
                seen_repo_branches.add(pair)

        git_url = entry.get("git_url")
        if not isinstance(git_url, str) or not git_url:
            errors.append(f"{prefix}.git_url: must be a non-empty string")
        elif not (git_url.startswith("https://") or (allow_local and (git_url.startswith("file://") or git_url.startswith("/")))):
            errors.append(f"{prefix}.git_url: must be https:// URL (local remotes disabled)")

        roots = entry.get("allowed_runtime_roots")
        if not isinstance(roots, list) or not roots:
            errors.append(f"{prefix}.allowed_runtime_roots: must be a non-empty list")
        else:
            for r_idx, r_val in enumerate(roots):
                if not isinstance(r_val, str) or _lexical_posix_norm(r_val) is None:
                    errors.append(f"{prefix}.allowed_runtime_roots[{r_idx}]: invalid absolute path {r_val!r}")

        lock_roots = entry.get("allowed_lock_roots")
        if lock_roots is not None:
            if not isinstance(lock_roots, list) or not lock_roots:
                errors.append(f"{prefix}.allowed_lock_roots: must be a non-empty list")
            else:
                for l_idx, l_val in enumerate(lock_roots):
                    if not isinstance(l_val, str) or _lexical_posix_norm(l_val) is None:
                        errors.append(f"{prefix}.allowed_lock_roots[{l_idx}]: invalid absolute path {l_val!r}")

        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            errors.append(f"{prefix}.enabled: must be a boolean")
        if "staging_root" in entry:
            if isinstance(repo, str) and (repo == "jcv-podcast" or repo.endswith("/jcv-podcast")):
                errors.append(
                    f"{prefix}.staging_root: jcv-podcast 不可設定 staging_root（feed_release.py、replay_gate.py 會從原始碼位置往上找 mirrors）"
                )
            else:
                esr = entry["staging_root"]
                esr_norm = _lexical_posix_norm(esr) if isinstance(esr, str) else None
                if esr_norm is None or esr_norm == PurePosixPath("/"):
                    errors.append(f"{prefix}.staging_root: must be a clean absolute path")
        if "staging_min_free_gib" in entry:
            smf = entry["staging_min_free_gib"]
            if not isinstance(smf, (int, float)) or isinstance(smf, bool) or not math.isfinite(smf) or smf <= 0:
                errors.append(f"{prefix}.staging_min_free_gib: must be a positive finite number")
        display_name = entry.get("display_name")
        if display_name is not None:
            if (
                not isinstance(display_name, str)
                or not display_name.strip()
                or "\x00" in display_name
                or "\n" in display_name
                or "\r" in display_name
            ):
                errors.append(f"{prefix}.display_name: must be a non-empty single-line string")
        approved_sha256 = entry.get("approved_contract_sha256")
        if approved_sha256 is not None:
            if not isinstance(approved_sha256, str) or not SHA256_RE.fullmatch(approved_sha256):
                errors.append(f"{prefix}.approved_contract_sha256: must be 64-char lowercase hex")
    return errors


def validate_contract(
    contract: object,
    *,
    registry: dict | None = None,
    check_filesystem: bool = False,
    expected_repo: str | None = None,
    expected_branch: str | None = None,
) -> list[str]:
    """Validate a parsed deploy/cd.json contract against schema, command safety, and optional registry."""
    errors: list[str] = []
    if not isinstance(contract, dict):
        return ["contract root must be a JSON object"]

    extra_top = set(contract.keys()) - CONTRACT_TOP_KEYS
    if extra_top:
        errors.append(f"unknown top-level fields: {sorted(extra_top)}")

    if contract.get("schema") != CONTRACT_SCHEMA:
        errors.append(f"schema must be {CONTRACT_SCHEMA!r}")

    repo = contract.get("repo")
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        errors.append("repo must match 'owner/name'")
    elif expected_repo is not None and repo != expected_repo:
        errors.append(f"contract repo {repo!r} does not match expected {expected_repo!r}")

    branch = contract.get("release_branch")
    if not isinstance(branch, str) or not branch or "\x00" in branch or _has_parent_traversal(branch):
        errors.append("release_branch must be a non-empty branch name")
    elif expected_branch is not None and branch != expected_branch:
        errors.append(f"contract release_branch {branch!r} does not match expected {expected_branch!r}")

    req_checks = contract.get("required_checks")
    if not isinstance(req_checks, list) or not req_checks:
        errors.append("required_checks must be a non-empty array")
    else:
        seen_checks: set[str] = set()
        for idx, chk in enumerate(req_checks):
            if not isinstance(chk, str) or not chk.strip():
                errors.append(f"required_checks[{idx}]: must be a non-empty string")
            elif chk in seen_checks:
                errors.append(f"required_checks[{idx}]: duplicate check {chk!r}")
            else:
                seen_checks.add(chk)

    if "blackout_windows" in contract:
        bw_list = contract["blackout_windows"]
        if not isinstance(bw_list, list):
            errors.append("blackout_windows must be an array")
        else:
            for idx, win in enumerate(bw_list):
                errors.extend(validate_blackout_window(win, label=f"blackout_windows[{idx}]"))

    if "manual_gate_paths" in contract:
        mgp = contract["manual_gate_paths"]
        if not isinstance(mgp, list):
            errors.append("manual_gate_paths must be an array")
        else:
            for idx, pat in enumerate(mgp):
                errors.extend(validate_relative_pattern(pat, label=f"manual_gate_paths[{idx}]"))

    components = contract.get("components")
    if not isinstance(components, list) or not components:
        errors.append("components must be a non-empty array")
        return errors

    repo_entry = None
    if registry is not None:
        reg_errors = validate_registry(registry)
        if reg_errors:
            errors.extend(reg_errors)
        elif isinstance(repo, str):
            matches = [item for item in registry.get("repos", []) if item.get("repo") == repo]
            if not matches:
                errors.append(f"repo {repo!r} is not in registry allowlist")
            else:
                branch_matches = [item for item in matches if item.get("release_branch") == branch]
                if branch_matches:
                    repo_entry = branch_matches[0]
                elif len(matches) == 1:
                    repo_entry = matches[0]
                    if branch != repo_entry.get("release_branch"):
                        errors.append(
                            f"release_branch {branch!r} does not match registry release_branch {repo_entry.get('release_branch')!r}"
                        )
                else:
                    if expected_branch is not None:
                        expected_matches = [item for item in matches if item.get("release_branch") == expected_branch]
                        if expected_matches:
                            repo_entry = expected_matches[0]
                    errors.append(
                        f"release_branch {branch!r} does not match any registry release_branch for {repo!r}: {[item.get('release_branch') for item in matches]!r}"
                    )

    seen_ids: set[str] = set()
    for c_idx, comp in enumerate(components):
        c_label = f"components[{c_idx}]"
        if not isinstance(comp, dict):
            errors.append(f"{c_label}: must be an object")
            continue

        extra_comp = set(comp.keys()) - COMPONENT_KEYS
        if extra_comp:
            errors.append(f"{c_label}: unknown fields: {sorted(extra_comp)}")

        comp_id = comp.get("id")
        if not isinstance(comp_id, str) or not COMPONENT_ID_RE.fullmatch(comp_id):
            errors.append(f"{c_label}.id: must match {COMPONENT_ID_RE.pattern!r}")
        elif comp_id in seen_ids:
            errors.append(f"{c_label}.id: duplicate component id {comp_id!r}")
        else:
            seen_ids.add(comp_id)

        runtime_root = comp.get("runtime_root")
        if not isinstance(runtime_root, str) or _lexical_posix_norm(runtime_root) is None:
            errors.append(f"{c_label}.runtime_root: must be a clean absolute path without '..'")
        elif repo_entry is not None:
            allowed_roots = repo_entry.get("allowed_runtime_roots", [])
            if not is_path_within_prefixes(runtime_root, allowed_roots, resolve_symlinks=check_filesystem):
                errors.append(
                    f"{c_label}.runtime_root: {runtime_root!r} is outside allowed_runtime_roots {allowed_roots!r}"
                )

        pf = comp.get("path_filters")
        if not isinstance(pf, list) or not pf:
            errors.append(f"{c_label}.path_filters: must be a non-empty array")
        else:
            for p_idx, pat in enumerate(pf):
                errors.extend(validate_relative_pattern(pat, label=f"{c_label}.path_filters[{p_idx}]"))

        budget = comp.get("budget_sec")
        if not _is_int(budget) or not (1 <= budget <= 1800):
            errors.append(f"{c_label}.budget_sec: must be an integer between 1 and 1800")

        if "requires_human" in comp and not isinstance(comp["requires_human"], bool):
            errors.append(f"{c_label}.requires_human: must be a boolean")

        if "maintenance_marker" in comp and not isinstance(comp["maintenance_marker"], bool):
            errors.append(f"{c_label}.maintenance_marker: must be a boolean")

        if "keep_releases" in comp:
            kr = comp["keep_releases"]
            if not _is_int(kr) or kr < 3:
                errors.append(f"{c_label}.keep_releases: must be an integer >= 3")

        if "blackout_windows" in comp:
            cbw = comp["blackout_windows"]
            if not isinstance(cbw, list):
                errors.append(f"{c_label}.blackout_windows: must be an array")
            else:
                for w_idx, win in enumerate(cbw):
                    errors.extend(validate_blackout_window(win, label=f"{c_label}.blackout_windows[{w_idx}]"))

        if "natural_acceptance" in comp:
            na = comp["natural_acceptance"]
            if not isinstance(na, list) or any(not isinstance(item, str) or not item for item in na):
                errors.append(f"{c_label}.natural_acceptance: must be an array of non-empty strings")

        if "lock_files" in comp:
            lf = comp["lock_files"]
            if not isinstance(lf, list):
                errors.append(f"{c_label}.lock_files: must be an array")
            else:
                allowed_locks = (
                    repo_entry.get("allowed_lock_roots", ["/Volumes/JCV-Projects/runtime"])
                    if repo_entry is not None
                    else ["/Volumes/JCV-Projects/runtime"]
                )
                for l_idx, l_path in enumerate(lf):
                    if not isinstance(l_path, str) or _lexical_posix_norm(l_path) is None:
                        errors.append(f"{c_label}.lock_files[{l_idx}]: invalid absolute path {l_path!r}")
                    elif repo_entry is not None and not is_path_within_prefixes(
                        l_path, allowed_locks, resolve_symlinks=check_filesystem
                    ):
                        errors.append(
                            f"{c_label}.lock_files[{l_idx}]: {l_path!r} is outside allowed_lock_roots {allowed_locks!r}"
                        )

        for phase, min_cmds in (
            ("preflight", 0),
            ("prepare_release", 1),
            ("activate", 1),
            ("healthcheck", 1),
            ("rollback", 1),
        ):
            cmds = comp.get(phase)
            if not isinstance(cmds, list) or len(cmds) < min_cmds:
                req_msg = "non-empty array" if min_cmds > 0 else "array"
                errors.append(f"{c_label}.{phase}: must be a {req_msg} of command argv arrays")
                continue
            for cmd_idx, cmd in enumerate(cmds):
                errors.extend(validate_argv_command(cmd, label=f"{c_label}.{phase}[{cmd_idx}]"))

    return errors


def load_json_file(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a JCV deploy/cd.json contract (jcv.cd-contract/v1)")
    parser.add_argument("contract", help="Path to deploy/cd.json")
    parser.add_argument("--registry", help="Optional path to registry.json for allowlist & path prefix checks")
    parser.add_argument("--check-fs", action="store_true", help="Resolve symlinks against existing paths on disk")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON result")
    args = parser.parse_args(argv)

    try:
        contract = load_json_file(Path(args.contract))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        err = f"failed to read contract: {type(exc).__name__}: {exc}"
        if args.json:
            print(json.dumps({"ok": False, "errors": [err]}, ensure_ascii=False))
        else:
            print(err, file=sys.stderr)
        return 1

    registry = None
    if args.registry:
        try:
            loaded_reg = load_json_file(Path(args.registry))
            if not isinstance(loaded_reg, dict):
                raise ValueError("registry root must be an object")
            registry = loaded_reg
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            err = f"failed to read registry: {type(exc).__name__}: {exc}"
            if args.json:
                print(json.dumps({"ok": False, "errors": [err]}, ensure_ascii=False))
            else:
                print(err, file=sys.stderr)
            return 1

    errors = validate_contract(contract, registry=registry, check_filesystem=args.check_fs)
    ok = len(errors) == 0
    if args.json:
        print(json.dumps({"ok": ok, "schema": CONTRACT_SCHEMA, "errors": errors}, ensure_ascii=False))
    elif ok:
        print(f"OK: {args.contract} ({CONTRACT_SCHEMA})")
    else:
        for item in errors:
            print(f"ERROR: {item}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
