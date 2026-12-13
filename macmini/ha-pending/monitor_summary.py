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


def rk_current_error(text):
    """Check the entire link without normalizing, truncating or echoing it."""
    if len(text) > 300:
        return "link too long"
    if re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", text):
        return "control character or line break"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "invalid UTF-8"
    if PRIVATE.search(text):
        return "masked link"
    return None
