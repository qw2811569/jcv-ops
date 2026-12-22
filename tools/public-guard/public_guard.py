"""Stop Google Drive IDs and the owner's ruling texts from entering a public repository.

A push is already public, so the pre-push hook is the real gate and CI is the backstop.
Every commit is read, not just the final diff: text added and removed again stays in history.
Findings name the place and a short hash, never the value itself.

  public_guard.py range BASE HEAD       check the commits in BASE..HEAD (CI)
  public_guard.py pre-push REMOTE       check what a push would publish (git hook, refs on stdin)

.public-guard-allow in the repository root lists exceptions, one per line: the full SHA-256 of a value
that is meant to be public, or `path:<glob>` for downloaded third-party pages (Drive IDs only).
Standard library only; Python 3.9 or newer.
"""
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path
import re
import subprocess
import sys

ZERO = re.compile(r"0+\Z")
EDGE = r"A-Za-z0-9_-"
# File and folder IDs have 33 characters, native Docs 44, old folders 28 (0B...).
BARE_ID = re.compile(rf"(?<![{EDGE}])(?:1[{EDGE}]{{32}}|1[{EDGE}]{{43}}|0B[{EDGE}]{{26}})(?![{EDGE}])")
LINK_ID = re.compile(rf"(?:drive|docs|drive\.usercontent)\.google\.com/[^\s\"'<>]*?(?:/d/|/folders/|[?&]id=)([{EDGE}]{{19,}})")
SYNTHETIC = re.compile(r"test|fake|example|dummy|fixture|synthetic|sample|placeholder|xxxx", re.I)
RULING_FILE = re.compile(r"(?:^|/)owner-rulings\.jsonl\Z")
RULING_KEY = re.compile(r'\\?"(?:owner_words|owner_statement|owner_verbatim)\\?"\s*:\s*\\?"(?!（無）|\\?")')
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|fixtures?)/|[._-]test\.|(?:^|/)test_[^/]*\Z")
LOCK_FILE = re.compile(r"(?:^|/)(?:package-lock\.json|pnpm-lock\.yaml|yarn\.lock)\Z")
HUNK = re.compile(r"(@@+) .*?\+([0-9]+)(?:,[0-9]+)? @@")
MARK = "\x01commit "


def git(*args):
    proc = subprocess.run(["git", *args], capture_output=True)
    if proc.returncode:
        raise RuntimeError("git " + args[0] + " failed: " + proc.stderr.decode("utf-8", "replace").strip()[:300])
    return proc.stdout.decode("utf-8", "replace")


def looks_real(value):
    return (len(set(value)) >= 12 and re.search("[a-z]", value) and re.search("[A-Z]", value)
            and re.search("[0-9]", value[1:]) and not SYNTHETIC.search(value))


def ids(text):
    found = {m.group() for m in BARE_ID.finditer(text) if looks_real(m.group())}
    return found | {m.group(1) for m in LINK_ID.finditer(text) if looks_real(m.group(1))}


def scan(log, allowed=frozenset(), third_party=()):
    """Read `git log -p` text and return (commit, place, rule, short hash) rows."""
    rows, commit, path, line_no, columns = [], None, None, 0, 0
    added, removed = [], set()

    def flush():
        for place, value in added:
            digest = hashlib.sha256(value.encode()).hexdigest()
            # An ID that the same commit also removes was already public: the line only moved.
            if value not in removed and digest not in allowed:
                rows.append((commit, place, "drive-id", digest[:8]))
        added.clear()
        removed.clear()

    for line in log.split("\n"):
        if line.startswith(MARK):
            flush()
            commit, path, columns = line[len(MARK):], None, 0
        elif line.startswith("diff --"):
            path, columns = None, 0
        elif columns == 0 and line.startswith("+++ "):
            name = line[4:].rstrip("\t")
            path = None if name == "/dev/null" else name[2:] if name.startswith("b/") else name.strip('"')[2:]
        elif HUNK.match(line):
            match = HUNK.match(line)
            columns, line_no = len(match.group(1)) - 1, int(match.group(2))
        elif columns and line[:1] in ("+", "-", " "):
            prefix, text = line[:columns], line[columns:]
            if "-" in prefix:
                removed.update(ids(text))
                continue
            if "+" in prefix and path and not LOCK_FILE.search(path):
                place = f"{path}:{line_no}"
                if not any(fnmatchcase(path, glob) for glob in third_party):
                    added.extend((place, value) for value in ids(text))
                if RULING_FILE.search(path) or (RULING_KEY.search(text) and not TEST_FILE.search(path)):
                    digest = hashlib.sha256(text.encode()).hexdigest()
                    if digest not in allowed:
                        rows.append((commit, place, "owner-ruling", digest[:8]))
            line_no += 1
        elif path is None and commit and not line.startswith(("index ", "--- ", "new ", "deleted ", "old ", "similarity ",
                                                              "rename ", "copy ", "mode ", "Binary ")):
            added.extend(("commit message", value) for value in ids(line))
    flush()
    return rows


def check(revisions):
    top = Path(git("rev-parse", "--show-toplevel").strip())
    try:
        text = (top / ".public-guard-allow").read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    entries = {line.split("#")[0].strip() for line in text.splitlines()} - {""}
    third_party = sorted(entry[5:] for entry in entries if entry.startswith("path:"))
    log = git("-c", "core.quotepath=false", "log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
              "--diff-merges=dense-combined", "--src-prefix=a/", "--dst-prefix=b/",
              "--format=" + MARK.replace("\x01", "%x01") + "%h%n%B", *revisions)
    return scan(log, entries, third_party)


def main(argv):
    if len(argv) == 3 and argv[0] == "range":
        rows = check([f"{argv[1]}..{argv[2]}"])
    elif len(argv) >= 2 and argv[0] == "pre-push":
        heads = [fields[1] for fields in map(str.split, sys.stdin) if len(fields) == 4 and not ZERO.match(fields[1])]
        rows = check([*heads, "--not", f"--remotes={argv[1]}"]) if heads else []
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for commit, place, rule, digest in rows:
        print(f"public-guard: {rule} {commit} {place} sha256={digest}", file=sys.stderr)
    if rows:
        print(f"public-guard: BLOCKED, {len(rows)} finding(s). 這個庫是公開的：Drive 連結／ID 和本人裁示原文不能進來。", file=sys.stderr)
        return 1
    print("public-guard: ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (RuntimeError, OSError) as error:
        print(f"public-guard: cannot check, push refused ({error})", file=sys.stderr)
        sys.exit(1)
