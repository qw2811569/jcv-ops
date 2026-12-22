"""Stop Google Drive IDs and the owner's ruling texts from entering a public repository.

A push is already public, so the pre-push hook is the real gate and CI is the backstop.
Every commit is read, not just the final diff: text added and removed again stays in history.
File names, file contents, commit and tag messages and ref names count; packed files (zip, docx) are not opened.
Findings name the place and a SHA-256, never the value itself.

  public_guard.py range BASE HEAD       check the commits in BASE..HEAD (CI)
  public_guard.py pre-push URL          check what a push would publish (git hook, refs on stdin)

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

EDGE = "A-Za-z0-9_-"
# File and folder IDs have 33 characters, native Docs 44, old folders 28 (0B...). A name may touch one with - or _.
BARE_ID = re.compile(rf"(?:(?<![{EDGE}])|(?<=[_-]))(?=(1[{EDGE}]{{43}}|1[{EDGE}]{{32}}|0B[{EDGE}]{{26}})(?:[_-]|(?![{EDGE}])))")
LINK_ID = re.compile(rf"(?:drive|docs|drive\.usercontent)\.google\.com/[^\s\"'<>]{{0,300}}?(?:/d/(?:e/)?|/folders/|[?&]id=)([{EDGE}]{{19,}})")
BASE64 = re.compile(r"[A-Za-z0-9+/]{120,}")
ESCAPE = re.compile(r"\\u([0-9A-Fa-f]{4})|%([0-9A-Fa-f]{2})|\\([nrt/])|(&amp;)|\x1b\[[0-9;]*m")
# Dates such as those in session file names; the digits after them can look like the start of an ID.
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d(?:-\d\d)?")
SYNTHETIC = re.compile(r"test|fake|example|dummy|fixture|synthetic|sample|placeholder|xxxx", re.I)
RULING_FILE = re.compile(r"(?i)(?:^|/)(?:[^/]*owner[-_]?rulings?|rulings?[-_]\d)[^/]*\.(?:jsonl?|ya?ml|md)\Z")
KEY = r"(?:owner_?words\w*|verbatim_owner_words|owner_?statement|owner_?verbatim|user_?quote)"
QUOTE = r"""\\?["']"""
RULING_KEY = re.compile(rf"""(?ix) {KEY} (?:{QUOTE})? \s*[:=]\s* (?: \[\s*\Z | \[?\s*{QUOTE} (?!（無）|{QUOTE}) )  # text or a list of texts
                             | {KEY} {QUOTE} \s*:\s* (?: \Z | \{{\s*{QUOTE}(?:text|words|quote|raw|original|zh) )  # value elsewhere
                             | owner_?ruling (?:{QUOTE})? \s*[:=]\s* {QUOTE} [^"']*[\u4e00-\u9fff]  # often only a number""")
RULING_YAML = re.compile(rf"(?i)^[\s-]*{KEY}\s*:(?!\s*(?:(?:true|false|null|~|\[\]|（無）)\s*(?:#|\Z)|#))")
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|fixtures?)/|[._-]test\.|(?:^|/)test_[^/]*\Z")
LOCK_FILE = re.compile(r"(?:^|/)(?:package-lock\.json|pnpm-lock\.yaml|yarn\.lock)\Z")
HINT = re.compile(rf"1[{EDGE}]{{32}}|0B[{EDGE}]{{26}}|google\.com|owner|user_?quote", re.I)


def git(*args, stdin=b""):
    proc = subprocess.run(["git", "--no-replace-objects", *args], input=stdin, capture_output=True)
    if proc.returncode:
        raise RuntimeError("git " + args[0] + " failed: " + proc.stderr.decode("utf-8", "replace").strip()[:300])
    return proc.stdout.decode("utf-8", "replace")


def decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    # Mostly NUL in between means UTF-16 without a mark; otherwise NUL separates fields.
    wide = data[:2000].count(0) * 3 > len(data[:2000])
    return data.replace(b"\0", b"" if wide else b" ").decode("utf-8", "replace")


def unescape(text):
    def plain(match):
        code = match[1] or match[2]
        char = chr(int(code, 16)) if code else {"/": "/"}.get(match[3], "&" if match[4] else " ")
        return char if char.isprintable() and not (match[2] and ord(char) > 126) else " "
    return ESCAPE.sub(plain, ESCAPE.sub(plain, text))


class Objects:
    """Read raw objects, so attributes, encodings and diff settings cannot hide anything."""

    def __init__(self):
        self.proc = subprocess.Popen(["git", "--no-replace-objects", "cat-file", "--batch"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, name):
        self.proc.stdin.write(name.encode() + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().split()
        if len(header) != 3:
            return "missing", ""
        data = self.proc.stdout.read(int(header[2]) + 1)
        return header[1].decode(), decode(data[:-1])

    def close(self):
        self.proc.communicate()


def ids(text):
    text = STAMP.sub(" ", unescape(text))
    found = {m[1] for m in LINK_ID.finditer(text) if len(set(m[1])) >= 12}
    for match in BARE_ID.finditer(BASE64.sub(" ", text)):
        value = match[1]
        if (len(set(value)) >= 12 and re.search("[a-z]", value) and re.search("[A-Z]", value)
                and (re.search("[0-9]", value[1:]) or not re.search("[_-]", value))):
            found.add(value)
    return {value for value in found if not SYNTHETIC.search(value)}


def findings(path, text, third_party=()):
    """Return {(rule, value): line} for one file or message; line 0 is the path itself."""
    found = {("drive-id", value): 0 for value in ids(path)}
    ruling_file = RULING_FILE.search(path)
    if LOCK_FILE.search(path) or not (ruling_file or HINT.search(text)):
        return found
    foreign = any(fnmatchcase(path, glob) for glob in third_party)
    yaml = path.endswith((".yml", ".yaml"))
    for number, line in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        for value in () if foreign else ids(line):
            found.setdefault(("drive-id", value), number)
        if line.strip() and (ruling_file or not TEST_FILE.search(path) and (
                RULING_KEY.search(unescape(line)) or yaml and RULING_YAML.search(line))):
            found.setdefault(("owner-ruling", line.strip()), number)
    return found


def changes(commits):
    """Return {commit: [{path: (old blob, new blob)} per parent]}."""
    fields = iter(git("diff-tree", "--stdin", "-r", "-m", "--root", "-z", "--no-renames",
                      stdin="\n".join(commits).encode() + b"\n").split("\0"))
    result = {}
    for field in fields:
        if field.startswith(":"):
            old_mode, new_mode, old, new, _ = field[1:].split(" ")
            result[commit][-1][next(fields)] = (old if old_mode != "160000" else "", new if new_mode != "160000" else "")
        elif field.strip():
            commit = field.strip()[:40]
            result.setdefault(commit, []).append({})
    return result


def check(revisions, tags=(), names=()):
    top = Path(git("rev-parse", "--show-toplevel").strip())
    allow = top / ".public-guard-allow"
    text = allow.read_text(encoding="utf-8", errors="replace") if allow.is_file() else ""
    allowed = {line.split("#")[0].strip() for line in text.splitlines()} - {""}
    third_party = sorted(entry[5:] for entry in allowed if entry.startswith("path:"))
    rows, objects, cache = [], Objects(), {}

    def report(where, place, found):
        for (rule, value), line in found.items():
            digest = hashlib.sha256(value.encode()).hexdigest()
            if digest not in allowed:
                for secret in ids(place):
                    place = place.replace(secret, "<id>")
                rows.append((where, f"{place}:{line}" if line else place, rule, digest))

    def look(path, blob):
        if not blob.strip("0"):
            return {}
        if (path, blob) not in cache:
            kind, body = objects.read(blob)
            if kind != "blob":
                raise RuntimeError(f"cannot read a file of the push ({kind})")
            cache[path, blob] = findings(path, body, third_party)
        return cache[path, blob]

    for name in names:
        report("push", "ref name", findings("", name))
    for tag in tags:
        report(tag[:10], "tag message", findings("", objects.read(tag)[1]))
    lines = [line.split() for line in git("rev-list", "--parents", *revisions).splitlines()] if revisions else []
    parents = {line[0]: line[1:] for line in lines}
    diffs = changes(parents) if parents else {}
    for commit in parents:
        message = objects.read(commit)[1].partition("\n\n")[2]
        report(commit[:10], "commit message", findings("", message))
        sides = diffs.get(commit, [])
        if len(sides) < max(1, len(parents[commit])):
            continue  # Nothing changed, or a merge that equals one of its parents.
        # A merge adds only what differs from every parent.
        paths = set(sides[0]).intersection(*sides[1:])
        # Whatever the same commit removes elsewhere was public already: the text only moved.
        before = {key for side in sides for path in (side if len(sides) == 1 else paths) for key in look(path, side[path][0])}
        for path in sorted(paths):
            new = look(path, sides[0][path][1])
            report(commit[:10], path, {key: line for key, line in new.items() if key not in before})
    objects.close()
    return rows


def pushed(lines):
    """Turn the hook's stdin into commits, tag objects and ref names."""
    heads, tags, names, objects = [], [], [], Objects()
    for line in filter(None, map(str.strip, lines)):
        fields = line.rsplit(" ", 3)
        if len(fields) != 4:
            raise RuntimeError("unexpected hook input")
        _, new, ref, _ = fields
        if not new.strip("0"):
            continue
        names.append(ref)
        kind, body = objects.read(new)
        while kind == "tag":
            tags.append(new)
            new = body.split("\n", 1)[0].split()[-1]
            kind, body = objects.read(new)
        if kind != "commit":
            raise RuntimeError(f"a pushed ref points to a {kind}")
        heads.append(new)
    objects.close()
    return heads, tags, names


def check_push(url, lines):
    heads, tags, names = pushed(lines)
    # Ask the remote what is public. Local tracking refs may still describe another repository.
    refs = dict(line.split("\t")[::-1] for line in git("ls-remote", "--heads", "--tags", url).splitlines())
    rows = []
    for attempt in range(2):
        objects = Objects()
        kinds = {sha: objects.read(sha)[0] for sha in set(refs.values())}
        objects.close()
        public = [sha for sha, kind in kinds.items() if kind in ("commit", "tag")]
        missing = [ref for ref, sha in refs.items() if kinds[sha] == "missing" and not ref.endswith("^{}")]
        rows = check([*heads, "--not", *public] if heads else [], tags, names)
        if not rows or not missing:
            break
        # A finding may be public already through a branch that moved on: get those commits and look again.
        git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, *missing)
    return rows


def main(argv):
    if len(argv) == 3 and argv[0] == "range" and all(argv):
        rows = check([f"{argv[1]}..{argv[2]}"])
    elif len(argv) == 2 and argv[0] == "pre-push":
        rows = check_push(argv[1], sys.stdin)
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
    except (RuntimeError, OSError, ValueError) as error:
        print(f"public-guard: cannot check, push refused ({error})", file=sys.stderr)
        sys.exit(1)
