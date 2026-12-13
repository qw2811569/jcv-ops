"""Shared by the MacBook sender and the isolated mac-mini entry points."""
import re

# Drop the rest of the line for headers and key/value pairs. Quoted values
# and cookies can themselves contain spaces, separators and escaped quotes.
PRIVATE = re.compile(
    r"""(?i)(?:authorization|cookie|credentials?|token|secret|password|passwd|pwd|api[_-]?key|"""
    r"""access[_-]?key|bearer|session(?:[_-]?id)?)["']?\s*[:=：＝].*|"""
    r"""(?:\bbearer|\bbasic|--(?:token|password|api-key))\s+.*|"""
    r"""(?:https?://|\?|gh[pousr]_|github_pat_|sk-|AIza|AKIA|xox[baprs]-|eyJ|\d{8,12}:)\S+|"""
    r"""(?<!\S)\S+@\S+|/Users/[^/\s]+"""
)


def safe_summary(text):
    line = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())
    return PRIVATE.sub("[REDACTED]", line)[:200]
